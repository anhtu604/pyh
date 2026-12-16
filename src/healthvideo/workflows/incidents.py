"""Structured failures and the shared workflow decision policy."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path, PureWindowsPath
from typing import Any, Literal

import yaml

from healthvideo.storage.files import (
    AgentEncodingError,
    canonical_json_hash,
    read_yaml,
    sha256_file,
    write_yaml_atomic,
)
from healthvideo.telemetry import ACTIVITY_FILE

Klass = Literal["code_defect", "deterministic_data", "transient", "content_quality",
                "doctor_decision"]
Action = Literal["run", "skip_no_change", "wait_dependency", "route_to_owner", "ticket",
                 "ask_doctor", "retry_after"]
ReleaseReason = Literal["input_changed", "ticket_fixed", "doctor_decision", "new_evidence"]
_TRANSIENT_BACKOFF = (120, 600, 1800)
_MAX_TECHNICAL_ATTEMPTS = 2
AGENT_LOOP_LIMIT = 3
AGENT_LOOP_CODE = "decision.agent_loop"
ANATOMY3D_LAYOUT_CODE = "anatomy3d.layout"
ILLUSTRATION_ACCOUNT_FIELD = "illustration.account_blocked"
ILLUSTRATION_ACCOUNT_OPTIONS = frozenset({
    "illustration_account_changed", "illustration_flux_configured", "illustration_provider_configured",
})
ILLUSTRATION_DAILY_LIMIT_CODE = "illustration.daily_limit"
# 3D.56: an agent CLI account locked by the provider (403/ToS) waits for the doctor; never rotates accounts.
AGENT_ACCOUNT_FIELD = "agent.account_blocked"
AGENT_ACCOUNT_OPTIONS = frozenset({"agent_account_restored", "agent_account_changed"})
_ACCOUNT_ANSWER_OPTIONS = {
    ILLUSTRATION_ACCOUNT_FIELD: ILLUSTRATION_ACCOUNT_OPTIONS,
    AGENT_ACCOUNT_FIELD: AGENT_ACCOUNT_OPTIONS,
}
DOCTOR_ACTION_REQUIREMENTS = frozenset({"pin", "gate", "account", "safety"})
_IDLE_DECISION_ACTIONS = frozenset({"ask_doctor", "ticket", "skip_no_change", "wait_dependency"})
_AGENT_FAILURE_OUTCOMES = frozenset({"validation_rejected", "locked_output_discarded", "failed"})
_AGENT_COMPLETION_OUTCOMES = frozenset({"submitted", "agent_progress"})
_SCOPE_EXPANSION_RE = re.compile(
    r"mở phạm vi|ngoài phạm vi|đồng thời storyboard và manifest|asset-manifest\.yaml|mất tham chiếu|"
    r"trả điều phối viên|không được phép sửa|scope violation|expand scope|"
    r"returned_out_of_scope|tệp khóa|file khóa|owner=storyboard_director",
    re.IGNORECASE,
)
_VISUAL_CONTENT_CODES = frozenset({
    "needs_asset.missing",
    "needs_asset.visual_exhausted",
    "needs_asset.credit_card",
    "needs_new_visual.exhausted",
    "review_budget.exhausted.visual",
    "video_qa.motion",
})
_VISUAL_CONTENT_TARGET_FILES = frozenset({
    "storyboard/storyboard.yaml",
    "assets/asset-manifest.yaml",
})
_VISUAL_CONTENT_TARGET_PREFIXES = ("assets/", "storyboard/parts/")
_SCENE_ID_TOKEN_RE = re.compile(r"\b(S\d+|HOOK|OUTRO)\b")
_VISUAL_ASSET_CAUSE_RE = re.compile(
    r"assets/|trùng ảnh|thiếu ảnh|ảnh minh h(?:ọa|oạ)|hình minh h(?:ọa|oạ)|"
    r"needs_asset|visual_exhausted|video_qa\.motion|đứng hình",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Target:
    file: str | None = None
    scene: str | None = None
    shot: str | None = None
    clip: str | None = None
    field: str | None = None


@dataclass(frozen=True)
class Incident:
    revision: str
    station: str
    code: str
    target: Target
    input_hash: str
    klass: Klass
    message: str = ""
    evidence: tuple[str, ...] = ()
    details: dict[str, Any] | None = None

    def key(self) -> str:
        return canonical_json_hash([*self._fault(), self.input_hash])

    def _fault(self) -> tuple:
        return self.revision, self.station, self.code, asdict(self.target)


@dataclass(frozen=True)
class Decision:
    action: Action
    reason: str
    owner_role: str | None = None
    retry_at: datetime | None = None
    missing: tuple[str, ...] = ()


class IncidentError(Exception):
    def __init__(self, incident: Incident):
        self.incident = incident
        super().__init__(incident.message or incident.code)


def normalize_legacy_reason(text: str) -> str:
    text = re.sub(r"\b(?:s\d+(?:_sh\d+)?|sh\d+|cl\d+|ch\d+)\b", "<id>", text.lower())
    text = re.sub(r"\b[0-9a-f]{12,}\b", "<h>", text)
    text = re.sub(r"\d+(?:\.\d+)?", "<n>", text)
    return " ".join(text.split())


class ValidationIncidentError(IncidentError, ValueError):
    """An expected validation failure that retains the ValueError API."""


class RuntimeIncidentError(IncidentError, RuntimeError):
    """A reported operation failure that retains the RuntimeError API."""


class EncodingIncidentError(IncidentError, AgentEncodingError):
    """A lossy agent artifact that can be submitted again."""


def encoding_error(station: str, file: str, error: AgentEncodingError) -> EncodingIncidentError:
    return EncodingIncidentError(Incident(
        "", station, "agent.encoding", Target(file=file), "", "transient", str(error),
    ))


def validation_error(
    station: str, code: str, target: Target, message: str, *,
    revision: str = "", klass: Klass = "deterministic_data",
    evidence: tuple[str, ...] = (), details: dict[str, Any] | None = None,
) -> ValidationIncidentError:
    return ValidationIncidentError(Incident(revision, station, code, target, "", klass,
                                            message, evidence, details))


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _strip_win_extended_prefix(text: str) -> str:
    return re.sub(r"^\\\\\?\\([A-Za-z]:)", r"\1", text)


def _path_regex(base: Path) -> re.Pattern[str]:
    parts = base.parts
    if not parts:
        return re.compile(r"(?!)")
    sep = r"(?:\\\\|\\|/)"
    escaped: list[str] = []
    for idx, part in enumerate(parts):
        cleaned = part.rstrip("\\/")
        if idx == 0 and part in ("\\", "/"):
            escaped.append(sep)
        else:
            escaped.append(re.escape(cleaned))
    if len(parts) == 1:
        pattern = escaped[0]
    elif parts[0] in ("\\", "/"):
        pattern = escaped[0] + sep.join(escaped[1:])
    else:
        pattern = sep.join(escaped)
    flags = re.IGNORECASE if sys.platform == "win32" else 0
    return re.compile(pattern, flags)


def _format_evidence_path(raw: object, *, root: Path | None = None) -> str | None:
    if raw is None:
        return None
    text = os.fsdecode(raw) if isinstance(raw, bytes) else str(raw)
    text = _strip_win_extended_prefix(text.strip())
    if not text:
        return None
    try:
        candidate = Path(text).resolve(strict=False)
    except (OSError, ValueError):
        return _scrub_paths_in_text(text, root=root)
    roots: list[Path] = []
    if root is not None:
        roots.append(root.resolve(strict=False))
    else:
        for base in (Path.cwd(), _repo_root()):
            resolved = base.resolve(strict=False)
            if resolved not in roots:
                roots.append(resolved)
    for base in roots:
        if candidate.is_relative_to(base):
            rel = candidate.relative_to(base).as_posix()
            return rel or "."
    try:
        home = Path.home().resolve(strict=False)
    except (OSError, RuntimeError):
        home = None
    if home is not None and candidate.is_relative_to(home):
        rel = candidate.relative_to(home).as_posix()
        return f"~/{rel}" if rel else "~"
    return candidate.as_posix()


def _scrub_paths_in_text(text: str, *, root: Path | None = None) -> str:
    if not text:
        return text
    cleaned = text
    roots: list[Path] = []
    if root is not None:
        roots.append(root.resolve(strict=False))
    else:
        for base in (Path.cwd(), _repo_root()):
            resolved = base.resolve(strict=False)
            if resolved not in roots:
                roots.append(resolved)
    sep = r"(?:\\\\|\\|/)"
    for base in roots:
        pattern = _path_regex(base)
        cleaned = re.sub(pattern.pattern + sep, "", cleaned, flags=pattern.flags)
        cleaned = pattern.sub(".", cleaned)
    try:
        home = Path.home().resolve(strict=False)
    except (OSError, RuntimeError):
        home = None
    if home is not None:
        cleaned = _path_regex(home).sub("~", cleaned)
    return cleaned


def _unclassified_evidence(exc: BaseException, *, root: Path | None = None) -> tuple[str, ...]:
    from healthvideo.workflows.production_retry import _sanitize_reason

    items: list[str] = []
    frames: list[str] = []
    origin = None
    tb = exc.__traceback__
    while tb is not None:
        origin = tb
        frame = tb.tb_frame
        module_name = frame.f_globals.get("__name__")
        if not module_name:
            module_name = _format_evidence_path(frame.f_code.co_filename, root=root) or frame.f_code.co_filename
        frames.append(f"{module_name}:{frame.f_code.co_name}:{tb.tb_lineno}")
        tb = tb.tb_next
    items.extend(frames[-5:])

    clean_message = _scrub_paths_in_text(_sanitize_reason(exc), root=root)
    if clean_message:
        items.append(f"message: {clean_message}")

    if isinstance(exc, OSError):
        recorded_paths = False
        for attr in ("filename", "filename2"):
            formatted = _format_evidence_path(getattr(exc, attr, None), root=root)
            if formatted:
                items.append(f"{attr}: {formatted}")
                recorded_paths = True
        if not recorded_paths and origin is not None:
            frame_locals = origin.tb_frame.f_locals
            for name in ("src", "dst", "path", "filename", "target"):
                val = frame_locals.get(name)
                if isinstance(val, (os.PathLike, str)) and str(val).strip():
                    formatted = _format_evidence_path(val, root=root)
                    if formatted:
                        items.append(f"{name}: {formatted}")

    return tuple(items)


def classify_exception(
    exc: BaseException, *, revision: str, station: str, input_hash: str = "", root: Path | None = None,
) -> Incident:
    from healthvideo.workflows.production_retry import _sanitize_reason

    seen: set[int] = set()
    current = exc
    while id(current) not in seen:
        if isinstance(current, IncidentError):
            return current.incident
        seen.add(id(current))
        cause = current.__cause__ or (None if current.__suppress_context__ else current.__context__)
        if cause is None:
            break
        current = cause

    origin = current.__traceback__
    while origin is not None and origin.tb_next is not None:
        origin = origin.tb_next
    if origin is None:
        location = f"{type(current).__module__}:{type(current).__name__}"
    else:
        frame = origin.tb_frame
        location = f"{frame.f_globals.get('__name__', frame.f_code.co_filename)}:{frame.f_code.co_name}"
    return Incident(
        revision,
        station,
        f"unclassified.{type(current).__name__}",
        Target(field=location),
        input_hash,
        "code_defect",
        _sanitize_reason(current),
        _unclassified_evidence(current, root=root),
    )


def exception_incident(
    exc: BaseException, *, revision: str, station: str, input_hash: str = "", root: Path | None = None,
) -> Incident:
    """Bind runtime context where the runner or retry ledger persists a failure."""
    failure = classify_exception(exc, revision=revision, station=station, input_hash=input_hash, root=root)
    return replace(failure, revision=failure.revision or revision, input_hash=failure.input_hash or input_hash)


@dataclass(frozen=True)
class LegacyIncident:
    code: str
    station: str
    klass: Klass
    identity: str
    reason: str
    signature: str
    target: Target = Target()
    scenes: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    log_paths: tuple[str, ...] = ()
    waiting_dev: bool = False
    usage: tuple[int, int] | None = None
    issues: tuple[str, ...] = ()
    findings: tuple[dict, ...] = ()
    auto_forbidden: bool = False
    matches_feedback: bool = False
    open_review_issue: bool = False
    shorts_handoff: bool = False
    guidance_target: Target | None = None
    whole_storyboard: bool = False


def legacy_incident(text: str, *, feedback: str = '') -> LegacyIncident:
    # ponytail: legacy text parse, xóa khi sổ cũ hết hạn
    from healthvideo.workflows import playbook

    reason = playbook.normalize_incident_reason(text.removeprefix("legacy:"))
    lower = reason.casefold()
    station_match = (re.search(r"agent không làm đổi trạng thái \(([a-z_]+)", text, re.IGNORECASE)
                     or re.search(r"^bước\s+([a-z_]+)", text.strip(), re.IGNORECASE))
    station = station_match[1] if station_match else "repair"
    identity = f"legacy:{normalize_legacy_reason(reason)}"
    stage = playbook.review_budget_stage_from_detail(text)
    budget = re.search(r"review\s*budget\s*exhausted[^a-z]*(script|visual|product)\b", text, re.IGNORECASE)
    if budget:
        stage = budget[1].lower()
        identity = re.sub(r"(?<=evidence=)[^;\r\n]*[/\\]review-budget\.yaml(?=;|$)",
                          "<review-budget>", identity, flags=re.IGNORECASE)
    if stage:
        station = f"{stage}_review"
    kind = "legacy.unknown"
    klass: Klass = "deterministic_data" if re.search(r"\bValueError:", text) else "code_defect"
    target = Target()
    scenes: set[str] = set()
    missing: list[str] = []
    findings: list[dict] = []
    if budget:
        kind = f"review_budget.exhausted.{stage}"
        klass = "content_quality"
    elif stage:
        kind = f"{stage}_review.editorial_stop"
        if stage == "product" and "lỗi vượt phạm vi thợ dựng" in lower:
            kind = "product_review.outside_scope"
        klass = "content_quality"
    elif lower.startswith("góp ý y khoa chưa có vị trí:"):
        kind, klass = "medical_revision.missing_location", "doctor_decision"
    elif lower.startswith(("needs_new_visual (", "needs_new_visual.exhausted:")):
        kind, klass = "needs_new_visual.exhausted", "content_quality"
    elif lower.startswith(("whisper tts qa blocked before render", "valueerror: whisper tts qa blocked before render")):
        kind, klass = "tts_qa", "doctor_decision"
    elif station == "revise_production" and text.casefold().startswith("agent không làm đổi trạng thái"):
        kind = "agent.no_state_change"
    elif "ngoài quyền sửa (editor)" in lower and lower.endswith("-> storyboard_director"):
        kind = "scope.storyboard_owner"
    elif "r5 quality failed" in lower or "r5 storyboard contract failed" in lower:
        kind, klass, station = "r5.presentation", "deterministic_data", "produce"
        target = Target(file="storyboard/storyboard.yaml")
        header = next((h for h in (
            "R5 quality failed (estimated=False):",
            "R5 quality failed (estimated=True):",
            "R5 storyboard contract failed:",
        ) if h in reason), None)
        if header:
            rows = reason.partition(header)[2].split("; owner=storyboard_director")
            for row in rows[:-1] if not rows[-1].strip() else ():
                match = re.fullmatch(r"(.*?)\s*frame \[(\d+),\d+\): (.+)", row.strip())
                if match is None or "; owner=" in row:
                    findings.clear()
                    break
                location, start, message = match.groups()
                local_scene = re.fullmatch(r"Scene (S\d+|HOOK|OUTRO) shot \S+", location)
                is_global = (start == "0" and re.match(r"D2 (?:story|mechanism) (?:median|P90)\b", message)
                             and (location.startswith("Scene/shot ") or location in {"", "Scene * shot *"}))
                issue_scenes = ([local_scene[1]] if local_scene else
                                list(dict.fromkeys(re.findall(r"\b(S\d+|HOOK|OUTRO)/", location))))
                if not issue_scenes and not is_global:
                    findings.clear()
                    break
                if re.match(r"D1 text \d+/\d+(?:\s*\([^)]*\))?\s+exceeds\s+\d+(?:\.\d+)?%", message):
                    rule = "r5.d1.text_fraction"
                else:
                    fault = re.sub(r"\bframes?\s*(?:\[\s*\d+\s*,\s*\d+\s*\)|\d+\b)", "", message,
                                   flags=re.IGNORECASE)
                    fault = re.sub(r"\bD1 text \d+/\d+(?:\s*\([^)]*\))?(?= exceeds\b)", "D1 text", fault)
                    fault = re.sub(r"(\bD2 (?:story|mechanism) median) [\d.]+s(?= outside\b)", r"\1", fault)
                    rule = " ".join(fault.casefold().split()).rstrip(".")
                findings.append({"scenes": issue_scenes, "global": bool(is_global), "message": message,
                                 "rule": rule})
        if not re.search(r"\bD2 (?:story|mechanism) (?:median|P90)\b", reason):
            if findings:
                local = {sid for item in findings for sid in item.get("scenes") or ()}
            else:
                local = set(re.findall(r"\b(?:Scene\s+|Scene/shot\s+)(S\d+|HOOK|OUTRO)\b", reason))
            if len(local) == 1:
                target = Target(file="storyboard/storyboard.yaml", scene=local.pop())
    else:
        asset = re.search(
            r"(?:^|:\s)(needs_asset\.(?:credit_card|visual_exhausted)|"
            r"thiếu asset y khoa có phép|thiếu component anatomy|creditcard requires used asset metadata|"
            r"visual review exhausted)\b",
            reason, re.IGNORECASE,
        )
        explicit = re.search(
            r"(?:^|:\s)(?:scene|part|cảnh)\s+(S\d+|HOOK|OUTRO)\s+needs_asset\b", reason, re.IGNORECASE,
        )
        if asset or explicit:
            marker = asset[1].casefold() if asset else ""
            kind = {"creditcard requires used asset metadata": "needs_asset.credit_card",
                    "visual review exhausted": "needs_asset.visual_exhausted"}.get(marker, marker)
            if not kind.startswith("needs_asset."):
                kind = "needs_asset.missing"
            klass = "deterministic_data"
            if explicit:
                scenes.add(explicit[1].upper())
            elif asset:
                scenes.update(re.findall(r"\b(?:S\d+|HOOK|OUTRO)\b", reason[asset.end():]))
            missing.extend(re.findall(r"\bvideo/src/anatomy/([A-Za-z0-9_]+)\.tsx\b", reason))
            names = re.search(r"thiếu component anatomy\s*[:(]\s*(\w+(?:\s*,\s*\w+)*)", reason, re.IGNORECASE)
            if names:
                missing.extend(re.findall(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b", names[1]))
        elif re.search(r"thiếu|missing|chưa có", reason, re.IGNORECASE):
            missing.extend(re.findall(
                r"\b(?:assets|posts|storyboard|script|reviews|evidence)/[\w./-]+\.(?:yaml|md|json)\b", reason,
            ))
    if kind == "legacy.unknown" and playbook.is_transient_network_error(text):
        kind, klass = "legacy.network_transient", "transient"
    usage = re.search(r"(?:Review budget exhausted:\s*\w+;|Ngân sách \w+ đã dùng)\s*(\d+)\s*/\s*(\d+)",
                      reason, re.IGNORECASE)
    issues = re.search(r"issues=\[([^\]]+)\]", reason)
    expected_feedback = normalize_legacy_reason(feedback)
    file_hint = re.search(
        r"(?:src|video|tools|script|storyboard|assets|evidence|explainer|posts|reviews)"
        r"/[A-Za-z0-9_./-]+\.(?:py|ts|tsx|yaml|yml|json|md)", text,
    )
    scene_hint = re.search(r"\b(S\d+|HOOK|OUTRO)\b", text)
    guidance_target = None
    if file_hint or scene_hint or re.search(r"zod|renderinputschema", text, re.IGNORECASE):
        guidance_target = Target(file=file_hint[0] if file_hint else "storyboard/storyboard.yaml",
                                 scene=scene_hint[0] if scene_hint else None)
    return LegacyIncident(
        kind, station, klass, identity, reason, playbook.incident_signature("repair", text),
        target, tuple(sorted(scenes)), tuple(dict.fromkeys(missing)),
        tuple(re.findall(r"^\s*log_path:\s*([^\r\n]+)", text, re.MULTILINE)),
        text.strip().startswith("Chờ dev lead sửa code:"),
        (int(usage[1]), int(usage[2])) if usage else None,
        tuple(item.strip(" '\"") for item in issues[1].split(",")) if issues else (),
        tuple(findings), playbook.is_auto_forbidden(detail=text),
        bool(expected_feedback and expected_feedback in normalize_legacy_reason(reason)),
        reason.startswith("Vấn đề còn mở"),
        bool(re.search(r"shorts-plan\.yaml|shorts_producer|cut\s+range|bàn\s+giao\s+shorts|clip\s+range",
                       reason, re.IGNORECASE)),
        guidance_target, bool(re.search(r"storyboard|d2 |r5", text, re.IGNORECASE)),
    )


def canonical_legacy_code(code: str) -> str:
    if code.startswith("legacy:"):
        old = legacy_incident(code)
        if old.code.startswith("review_budget.exhausted."):
            return old.identity
    return code


def routing_code(incident: Incident) -> str:
    if incident.code.startswith("legacy:"):
        return (incident.details or {}).get("legacy_code") or legacy_incident(incident.code).code
    return incident.code


def is_visual_content_target(target_file: str | None) -> bool:
    """Return True when ``target_file`` points to storyboard or scene asset artifacts."""
    if not isinstance(target_file, str) or not target_file.strip():
        return False
    norm = target_file.replace("\\", "/").strip().lstrip("./")
    return norm in _VISUAL_CONTENT_TARGET_FILES or norm.startswith(_VISUAL_CONTENT_TARGET_PREFIXES)


def is_visual_content_code(
    code: str | None,
    target_file: str | None = None,
    *,
    cause: str = "",
) -> bool:
    """Return True for visual/asset/presentation content errors that must never become code_defect."""
    raw = str(code or "").strip()
    if raw.startswith("legacy:"):
        raw = legacy_incident(raw).code
    base = raw.removeprefix("auto_resolution.")
    if base == "owner.missing_component":
        return False
    if base in _VISUAL_CONTENT_CODES or base.startswith(("needs_asset.", "needs_new_visual.")):
        return True
    if not is_visual_content_target(target_file):
        return False
    norm_target = str(target_file or "").replace("\\", "/").strip().lstrip("./")
    if base in {AGENT_LOOP_CODE, "owner.unlocated_target"} or "owner.unlocated_target" in (cause or ""):
        if norm_target.startswith("assets/"):
            return True
        return bool(_VISUAL_ASSET_CAUSE_RE.search(cause or ""))
    return False


def is_visual_content_incident(incident: Incident) -> bool:
    """Return True when ``incident`` belongs to visual/asset/presentation content repair."""
    if (incident.details or {}).get("loop_kind") == "no_change":
        return False
    return is_visual_content_code(
        routing_code(incident),
        incident.target.file,
        cause=incident.message,
    )


def extract_scene_ids(
    text: str | None,
    *,
    valid: set[str] | Mapping[str, Any] | None = None,
) -> list[str]:
    """Extract unique scene IDs (S01, HOOK, OUTRO) from text, preserving first-seen order."""
    if not isinstance(text, str) or not text:
        return []
    found: list[str] = []
    for scene in _SCENE_ID_TOKEN_RE.findall(text):
        if (valid is None or scene in valid) and scene not in found:
            found.append(scene)
    return found


def deterministic_owner(incident: Incident) -> str | None:
    """Read explicit finding ownership, including the legacy R5 storyboard contract."""
    if incident.klass != "deterministic_data":
        return None
    details = incident.details or {}
    for row in (details, *(details.get("findings") or ())):
        if isinstance(row, Mapping):
            owner = row.get("owner_role") or row.get("owner")
            if isinstance(owner, str) and owner.strip():
                return owner.strip()
    if (details.get("findings") and routing_code(incident) == "r5.presentation"
            and incident.target.file == "storyboard/storyboard.yaml"):
        return "storyboard_director"
    return None


def r5_presentation_scope(incident: Incident) -> dict[str, set[str]]:
    """Return blocking scene/shot targets. An empty shot set is a scene-level finding."""
    from healthvideo.workflows.gate_review import is_presentation_warning

    if (routing_code(incident) != "r5.presentation"
            or incident.station not in {"produce", "storyboard_design", "revise_product"}
            or incident.target.file != "storyboard/storyboard.yaml"
            or deterministic_owner(incident) != "storyboard_director"):
        return {}
    scope: dict[str, set[str]] = {}
    details = incident.details or {}
    if details.get("global"):
        return {}
    for row in details.get("findings") or ():
        if not isinstance(row, Mapping) or is_presentation_warning(row.get("rule")):
            continue
        if row.get("global") or not row.get("scenes"):
            return {}
        shot = row.get("shot")
        for scene in row["scenes"]:
            if not isinstance(scene, str) or extract_scene_ids(scene) != [scene]:
                return {}
            if not shot:
                scope[scene] = set()
            elif isinstance(shot, str) and (scene not in scope or scope[scene]):
                scope.setdefault(scene, set()).add(shot)
    return scope


def is_local_r5_contract(incident: Incident) -> bool:
    """Identify a local R5 storyboard contract failure (structured or parsed from blocked.txt)."""
    details = incident.details or {}
    findings = details.get("findings")
    return (
        incident.station in {"produce", "storyboard_design"}
        and routing_code(incident) == "r5.presentation"
        and "r5 storyboard contract failed:" in (incident.message or "").casefold()
        and incident.klass == "deterministic_data"
        and incident.target.file == "storyboard/storyboard.yaml"
        and not details.get("global")
        and bool(findings)
        and all(finding.get("scenes") and not finding.get("global") for finding in findings)
    )


def is_local_r5_production(incident: Incident) -> bool:
    """Identify a structured R5 failure that can be assigned to storyboard production repair."""
    if is_local_r5_contract(incident):
        return True
    details = incident.details or {}
    findings = details.get("findings")
    return (
        incident.station == "produce"
        and (
            (incident.code == "r5.presentation" and incident.message.startswith((
                "R5 quality failed (estimated=False):", "R5 presentation check failed:",
            )))
            or (incident.code == ANATOMY3D_LAYOUT_CODE
                and incident.target.scene and incident.target.field == "anatomy3d")
        )
        and incident.klass == "deterministic_data"
        and incident.target.file == "storyboard/storyboard.yaml"
        and not details.get("global")
        and bool(findings)
        and all(finding.get("scenes") and not finding.get("global") for finding in findings)
    )


def review_stage(incident: Incident, *, exhausted: bool = False) -> str | None:
    code = routing_code(incident)
    for stage in ("script", "visual", "product"):
        if code == f"review_budget.exhausted.{stage}":
            return stage
        if not exhausted and code in {f"{stage}_review.editorial_stop", f"{stage}_review.outside_scope"}:
            return stage
    return None


def blocked_metadata_path(path: Path) -> Path:
    return path.with_name("blocked-incident.yaml")


def write_blocked(path: Path, detail: str, failure: Incident) -> None:
    from healthvideo.workflows import holds

    holds.write_block(path.with_name(holds.FILE), {
        "reason": detail, "mtime_ns": time.time_ns(), "incident": asdict(failure),
    })


def read_blocked_incident(path: Path, revision: str) -> Incident | None:
    from healthvideo.workflows import holds

    block = holds.read(path.with_name(holds.FILE), "block") or {}
    if "incident" not in block:
        return None
    failure = incident_from_data(block["incident"])
    return failure if failure.revision == revision else None


def _now() -> datetime:
    return datetime.now(UTC)


def submitted_after(root: Path, slug: str, revision: str, station: str, since: datetime) -> bool:
    """Look for an accepted submission from this revision after another journal event."""
    for row in _read_journal(_logs(root, slug) / "incidents.yaml")["incidents"]:
        incident = row.get("incident") or {}
        if (incident.get("revision") == revision and incident.get("station") == station
                and any(attempt["outcome"] == "submitted" and datetime.fromisoformat(attempt["at"]) >= since
                        for attempt in row["attempts"])):
            return True
    return False


def _logs(root: Path, slug: str) -> Path:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", slug):
        raise ValueError("Mã dự án không hợp lệ.")
    return root / "topics/logs" / slug


@contextmanager
def _lock(path: Path, *, wait: bool = True) -> Iterator[bool]:
    from healthvideo.workflows.factory import FactoryAlreadyRunning, FactoryLock

    deadline = time.monotonic() + (5 if wait else 0)
    with ExitStack() as stack:
        while True:
            try:
                stack.enter_context(FactoryLock(path))
                break
            except FactoryAlreadyRunning:
                if time.monotonic() >= deadline:
                    if wait:
                        raise
                    yield False
                    return
                time.sleep(0.02)
        yield True


@contextmanager
def _journal(root: Path, slug: str) -> Iterator[dict[str, dict]]:
    from healthvideo.workflows import holds

    path = holds.path_for(root, slug)
    with holds.edit(path) as ledger:
        data = _validate_journal(ledger.get("journal"), path)
        entries = {item["key"]: item for item in data["incidents"]}
        yield entries
        if entries:
            ledger["journal"] = {**data, "incidents": list(entries.values())}


def _read_journal(path: Path) -> dict:
    from healthvideo.workflows import holds

    return _validate_journal(holds.read(path.with_name(holds.FILE), "journal"), path)


def _validate_journal(data: dict | None, path: Path) -> dict:
    if data is None:
        return {"version": 1, "incidents": []}
    try:
        entries = data["incidents"]
        if data.get("version") != 1 or not isinstance(entries, list) or any(
                not isinstance(row, dict) or not isinstance(row.get("key"), str)
                or not isinstance(row.get("attempts"), list)
                or not isinstance(row.get("releases"), list) for row in entries):
            raise ValueError("invalid incident rows")
        return data
    except (KeyError, TypeError, ValueError, yaml.YAMLError) as error:
        raise ValueError(f"Lịch sử sự cố không hợp lệ: {path}") from error


def _entry(entries: dict[str, dict], incident: Incident) -> dict:
    key = incident.key()
    entry = entries.setdefault(key, {"key": key, "attempts": [], "releases": [],
                                     "decision": None})
    evidence = (entry.get("incident") or {}).get("evidence", [])
    entry["incident"] = {**asdict(incident),
                         "evidence": sorted(set(evidence).union(incident.evidence))}
    return entry


def _record_attempt_at(root: Path, slug: str, incident: Incident, outcome: str, at: datetime, *,
                       consume_release: bool = True) -> None:
    at_utc = at.replace(tzinfo=UTC) if at.tzinfo is None else at.astimezone(UTC)
    stamp = at.isoformat()
    with _journal(root, slug) as entries:
        entry = _entry(entries, incident)
        attempt = {"at": stamp, "outcome": outcome}
        if outcome in _AGENT_FAILURE_OUTCOMES:
            attempt.update(message=incident.message, klass=incident.klass, evidence=list(incident.evidence))
        entry["attempts"].append(attempt)
        if not consume_release:
            return
        if outcome == "failed":
            for related in _fault_entries(entries, incident, entry):
                for release in related["releases"]:
                    if (_parse_iso_utc(release.get("at")) or at_utc) <= at_utc:
                        release.setdefault("used_at", stamp)
                        if release.get("why") == "ticket_fixed":
                            release.setdefault("dispatched_at", stamp)
        elif outcome == "dispatched":
            for related in _fault_entries(entries, incident, entry):
                for release in related["releases"]:
                    if (release.get("why") == "new_evidence"
                            and (_parse_iso_utc(release.get("at")) or at_utc) <= at_utc):
                        release.setdefault("used_at", stamp)


def record_attempt(root: Path, slug: str, incident: Incident, outcome: str) -> None:
    _record_attempt_at(root, slug, incident, outcome, _now())


def record_owner_exit(root: Path, slug: str, incident: Incident, decision: Decision) -> None:
    """Persist a handoff or question against the original incident, including legacy keys."""
    with _journal(root, slug) as entries:
        entry = _entry(entries, incident)
        entry["decision"] = {
            "action": decision.action, "reason": decision.reason, "owner_role": decision.owner_role,
        }
        if decision.action == "route_to_owner" and not any(
            row["outcome"] == "dispatched" for row in entry["attempts"]
        ):
            entry["attempts"].append({"at": _now().isoformat(), "outcome": "dispatched"})


_AGENT_LOG_NAME = re.compile(r"\d{8}T\d{12}-(?:agy|claude|codex|omniroute)\.log")
_VALIDATION_PASSED = re.compile(
    r"(?:validat\w*|kiểm tra)[^\r\n]{0,160}(?<!không )(?<!chưa )(?<!not )\b(?:passed|passes|đạt)\b",
    re.IGNORECASE,
)


def _agent_reported_validation(logs: Path, failure: Incident) -> bool:
    if not failure.code.startswith("agent.validation."):
        return False
    for item in failure.evidence:
        name = PureWindowsPath(item).name
        path = logs / name
        if not _AGENT_LOG_NAME.fullmatch(name) or path.is_symlink():
            continue
        try:
            with path.open("rb") as stream:
                end = stream.seek(0, os.SEEK_END)
                stream.seek(max(0, end - 16_384))
                summary = stream.read(16_384).decode("utf-8", errors="replace")
        except FileNotFoundError:
            continue
        if _VALIDATION_PASSED.search(summary):
            return True
    return False


def reports_scope_expansion(reason: str) -> bool:
    """Return True when an agent message reports a scope or cross-file constraint."""
    return bool(_SCOPE_EXPANSION_RE.search(reason or ""))


def _parse_iso_utc(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw.strip())
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _agent_loop_releases(
    entries: Sequence[dict], revision: str, station: str,
) -> Iterator[tuple[datetime, dict, bool]]:
    by_key = {row["key"]: row for row in entries}
    for row in entries:
        data = row.get("incident") or {}
        if (data.get("code"), data.get("revision"), data.get("station")) != (AGENT_LOOP_CODE, revision, station):
            continue
        for release in row["releases"]:
            if (release.get("why") in {"ticket_fixed", "doctor_decision", "presentation_rule_changed"}
                    and (at := _parse_iso_utc(release.get("at"))) is not None):
                yield at, data, False
        # An answered loop can fall back to decision.no_exit. Its input hash is
        # the loop key, and older tickets journaled releases without incident data.
        fallback = Incident(revision, station, "decision.no_exit", Target(), row["key"], "code_defect")
        for release in by_key.get(fallback.key(), {}).get("releases", ()):
            if (release.get("why") == "ticket_fixed"
                    and re.fullmatch(r"[0-9a-fA-F]{7,40}", str(release.get("commit") or ""))
                    and (at := _parse_iso_utc(release.get("at"))) is not None):
                yield at, data, True


def release_presentation_agent_loop(root: Path, slug: str, failure: Incident) -> None:
    """End the streak for a retired assignment while retaining its attempts."""
    with _journal(root, slug) as entries:
        releases = _entry(entries, failure)["releases"]
        if not any(row.get("why") == "presentation_rule_changed" for row in releases):
            releases.append({"at": _now().isoformat(), "why": "presentation_rule_changed"})


def repeated_no_change_fix(
    root: Path, slug: str, revision: str, station: str, *, limit: int = AGENT_LOOP_LIMIT,
) -> Incident | None:
    """Detect consecutive fixer/revise turns that changed no target files."""
    logs = _logs(root, slug)
    ledger_path = logs / "fix-ledger.yaml"
    if not ledger_path.is_file():
        return None
    try:
        raw = read_yaml(ledger_path)
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return None
    if not isinstance(raw, Mapping):
        return None
    entries = raw.get("entries")
    if not isinstance(entries, list) or not entries:
        return None

    try:
        journal = _read_journal(logs / "incidents.yaml")
    except (OSError, ValueError, yaml.YAMLError):
        journal = {"incidents": []}
    released_at = max((at for at, _, _ in _agent_loop_releases(journal["incidents"], revision, station)), default=None)

    filtered: list[tuple[datetime, dict[str, Any]]] = []
    for row in entries:
        if not isinstance(row, Mapping):
            continue
        if row.get("revision") != revision or row.get("step") != station:
            continue
        ts = _parse_iso_utc(row.get("at"))
        if ts is None:
            continue
        if released_at is not None and ts <= released_at:
            continue
        filtered.append((ts, dict(row)))

    if not filtered:
        return None

    ordered = [row for _, row in sorted(filtered, key=lambda item: item[0], reverse=True)]
    streak: list[dict[str, Any]] = []
    identity: tuple[str, str, tuple[str, ...], tuple[str, ...]] | None = None
    for row in ordered:
        if row.get("outcome") != "no_change":
            break
        signature = (
            str(row.get("step") or ""),
            str(row.get("owner_role") or ""),
            tuple(sorted(str(s) for s in (row.get("scenes") or ()))),
            tuple(sorted(str(i) for i in (row.get("issues") or ()))),
        )
        if identity is not None and signature != identity:
            break
        identity = signature
        streak.append(row)

    if len(streak) < limit or identity is None:
        return None

    latest = streak[0]
    latest_reason = str(latest.get("rejection") or "").strip()
    needs_scope_expansion = any(
        reports_scope_expansion(str(row.get("rejection") or "")) for row in streak[:limit]
    )
    target = (
        Target(file="storyboard/storyboard.yaml")
        if station in {"revise_product", "storyboard_design", "revise_production"}
        else Target()
    )
    message = f"Đã {len(streak)} lượt liên tiếp ở {station} ({identity[1]}) không đổi tệp đích"
    if latest_reason:
        message += f": {latest_reason}"
    return Incident(
        revision=revision,
        station=station,
        code=AGENT_LOOP_CODE,
        target=target,
        input_hash=canonical_json_hash(["no_change", identity, str(streak[-1].get("at") or "")]),
        klass="doctor_decision",
        message=message,
        evidence=(f"topics/logs/{slug}/fix-ledger.yaml",),
        details={
            "loop_kind": "no_change",
            "owner_role": identity[1],
            "scenes": list(identity[2]),
            "issues": list(identity[3]),
            "streak": len(streak),
            "needs_scope_expansion": needs_scope_expansion,
            "agent_reason": latest_reason,
        },
    )


def _agent_fault_message(message: str) -> str:
    return " ".join(re.sub(r"\b[0-9a-f]{32,64}\b", "<hash>", message.casefold()).split())


def repeated_agent_fault(root: Path, slug: str, revision: str, station: str) -> Incident | None:
    """Find the current streak of agent outcomes, independent of the input hash."""
    events = []
    logs = _logs(root, slug)
    journal = _read_journal(logs / "incidents.yaml")
    releases = list(_agent_loop_releases(journal["incidents"], revision, station))
    released_at = max((at for at, _, _ in releases), default=None)
    for row in journal["incidents"]:
        data = row.get("incident") or {}
        if (data.get("revision") != revision or data.get("station") != station
                or data.get("code") == AGENT_LOOP_CODE):
            continue
        failure = incident_from_data(data)
        outcomes = _AGENT_FAILURE_OUTCOMES | _AGENT_COMPLETION_OUTCOMES
        attempts = [item for item in row["attempts"] if item["outcome"] in outcomes]
        if not attempts and failure.code.startswith("agent.validation.") and failure.evidence:
            # Historical validation failures were journaled only when routed back to their owner.
            attempts = [item for item in row["attempts"] if item["outcome"] == "dispatched"][:1]
        for attempt in attempts:
            at = datetime.fromisoformat(attempt["at"])
            if released_at is not None and at <= released_at:
                continue
            outcome = attempt["outcome"]
            if outcome == "failed" and (
                failure.code == "dispatch"
                or ("message" not in attempt
                    and not any(_AGENT_LOG_NAME.fullmatch(PureWindowsPath(item).name) for item in failure.evidence))
            ):
                # A dispatch row or legacy diagnosis without an agent log is not an agent result.
                continue
            observed = replace(failure, message=attempt.get("message", failure.message),
                               klass=attempt.get("klass", failure.klass),
                               evidence=tuple(attempt.get("evidence", failure.evidence)))
            resolved = outcome in _AGENT_COMPLETION_OUTCOMES or observed.klass == "transient"
            technical = (outcome == "locked_output_discarded" or observed.klass == "code_defect"
                         or observed.code.startswith("agent.no_"))
            events.append((at, None if resolved else observed, technical))
    streak = []
    identity = None
    for at, failure, technical in sorted(events, key=lambda event: event[0], reverse=True):
        if failure is None:
            break
        message = _agent_fault_message(failure.message)
        signature = (*failure._fault(), message)
        if identity is not None and signature != identity:
            break
        identity = signature
        streak.append((at, failure, technical))
    if len(streak) < AGENT_LOOP_LIMIT:
        return repeated_no_change_fix(root, slug, revision, station)
    latest = streak[0][1]
    evidence = {
        item
        for at, failure, _ in streak[:AGENT_LOOP_LIMIT]
        for item in (*failure.evidence, f"{at.isoformat()} | incident {failure.key()}")
    }
    start = streak[-1][0].isoformat()
    # If the same fault returns after a developer fix, the new streak belongs
    # to dev even when the original loop reached dev through the fallback.
    prior_dev_fix = any(
        fallback_fixed and data["target"] == asdict(latest.target)
        and _agent_fault_message(data["message"].partition(f" lượt ở {station}: ")[2])
            == _agent_fault_message(latest.message or latest.code)
        for _, data, fallback_fixed in releases
    )
    return Incident(
        revision, station, AGENT_LOOP_CODE, latest.target,
        canonical_json_hash([identity, start]),
        "code_defect" if prior_dev_fix or any(technical or _agent_reported_validation(logs, failure)
                                             for _, failure, technical in streak[:AGENT_LOOP_LIMIT])
        else "doctor_decision",
        f"Cùng lỗi sau {len(streak)} lượt ở {station}: {latest.message or latest.code}",
        tuple(sorted(evidence)),
    )


def incident_from_data(data: dict) -> Incident:
    return Incident(**{**data, "target": Target(**data["target"]),
                       "evidence": tuple(data.get("evidence", ()))})


def reclassify_doctor_incidents(
    root: Path, *, dry_run: bool = True, now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Migrate the active invalid incidents reported by audit, in place by incident key."""
    from healthvideo.workflows import audit, doctor_questions, holds

    root = root.resolve()
    projects = audit._discover_projects(root)
    candidates: dict[str, list[audit.Violation]] = {}
    for violation in audit._check_doctor_decision_incidents(root, projects):
        candidates.setdefault(violation.slug, []).append(violation)

    changes: list[dict[str, Any]] = []
    stamp = (now or _now()).isoformat()
    for slug, violations in candidates.items():
        path = holds.path_for(root, slug)
        sections = {item.details["source"].partition(".")[0] for item in violations}
        ledger = (nullcontext({section: holds.read(path, section) for section in sections})
                  if dry_run else holds.edit(path))
        with ledger as data:
            manifest = read_yaml(root / "projects" / slug / "project.yaml")
            if (str(manifest.get("active_revision") or "") != projects[slug].revision
                    or manifest.get("state") in audit._TERMINAL_STATES):
                continue
            journal = (data.get("journal") or {}).get("incidents", ())
            rows = {row["key"]: row for row in journal if isinstance(row, dict) and "key" in row}
            for item in violations:
                source = item.details["source"]
                section, _, field = source.partition(".")
                key = item.details.get("incident_key")
                row = rows.get(key) if section == "journal" else data.get(section)
                if not isinstance(row, dict):
                    continue
                if section == "journal" and not audit._journal_doctor_decision_active(row):
                    continue
                payload = row.get(field or "incident")
                if (not isinstance(payload, dict)
                        or payload.get("klass") != "doctor_decision"
                        or payload.get("code") != item.details["incident_code"]
                        or payload.get("requires_doctor") in DOCTOR_ACTION_REQUIREMENTS
                        or doctor_questions.can_create_valid_question(payload)):
                    continue
                outer_revision = str(row.get("revision") or "") if section == "repair" else ""
                if not audit._revision_matches(payload.get("revision"), outer_revision, item.revision)[0]:
                    continue

                code = str(payload.get("code") or "")
                if code.startswith("legacy:"):
                    code = (payload.get("details") or {}).get("legacy_code") or legacy_incident(code).code
                klass = ("content_quality" if code == "case_conference" or code.startswith((
                    "review_budget.", "script_review.editorial_stop", "product_review.editorial_stop",
                    "visual_review.editorial_stop", "needs_asset.", "needs_new_visual.",
                )) else "code_defect")
                trace: dict[str, Any] = {
                    "at": stamp, "old_klass": "doctor_decision", "new_klass": klass,
                    "reason": "Mã sự cố không ánh xạ sang câu hỏi bác sĩ hợp lệ.",
                }
                changes.append({"slug": slug, "revision": item.revision, "source": source,
                                "incident_key": key, "code": code or "unknown", **trace})
                if dry_run:
                    continue
                payload["klass"] = klass
                if section == "journal":
                    decision = row.get("decision")
                    if isinstance(decision, dict) and decision.get("action") == "ask_doctor":
                        trace["previous_decision"] = decision
                        row["decision"] = None
                    row.setdefault("reclassifications", []).append(trace)
                else:
                    # A repair or block section can disappear when the project resumes.
                    data.setdefault("incident_reclassifications", []).append(changes[-1])
    return changes


def record_evidence(root: Path, slug: str, incident: Incident) -> None:
    with _journal(root, slug) as entries:
        _entry(entries, incident)


def incident_by_key(root: Path, slug: str, key: str) -> Incident | None:
    path = _logs(root, slug) / "incidents.yaml"
    for entry in _read_journal(path)["incidents"]:
        if entry["key"] == key and entry.get("incident"):
            return incident_from_data(entry["incident"])
    return None


def recorded_owner(root: Path, slug: str, key: str) -> str | None:
    for row in _read_journal(_logs(root, slug) / "incidents.yaml")["incidents"]:
        if row["key"] == key:
            prior = row.get("decision") or {}
            return prior.get("owner_role") if prior.get("action") == "route_to_owner" else None
    return None


def attempts_for(root: Path, slug: str, key: str) -> list[dict]:
    path = _logs(root, slug) / "incidents.yaml"
    return next((row["attempts"] for row in _read_journal(path)["incidents"] if row["key"] == key), [])


def local_r5_dispatch_count(root: Path, slug: str, incident: Incident) -> int:
    """Count actual handoffs covering the same R5 rules and locations in this revision."""
    def fault(item: Incident) -> set[tuple[str, str, str]]:
        return {
            (scene, finding.get("shot") or item.target.shot or "", finding["rule"])
            for finding in (item.details or {}).get("findings") or ()
            for scene in finding.get("scenes") or ()
        }

    path = _logs(root, slug) / "incidents.yaml"
    current_fault = fault(incident)
    if not current_fault:
        return 0
    current_code = routing_code(incident)
    count = 0
    for entry in _read_journal(path)["incidents"]:
        stored = entry.get("incident") or {}
        if stored.get("revision") != incident.revision:
            continue
        dispatched = sum(row["outcome"] == "dispatched" for row in entry["attempts"])
        if dispatched:
            previous = incident_from_data(stored)
            if (
                routing_code(previous) == current_code
                and is_local_r5_production(previous)
                and current_fault <= fault(previous)
            ):
                count += dispatched
    return count


def local_r5_contract_revision_count(root: Path, slug: str, revision: str) -> int:
    """Count total local R5 storyboard contract handoffs dispatched in ``revision``."""
    path = _logs(root, slug) / "incidents.yaml"
    count = 0
    for entry in _read_journal(path)["incidents"]:
        stored = entry.get("incident") or {}
        if stored.get("revision") != revision:
            continue
        dispatched = sum(row["outcome"] == "dispatched" for row in entry["attempts"])
        if dispatched:
            previous = incident_from_data(stored)
            if is_local_r5_contract(previous):
                count += dispatched
    return count


def local_r5_production_revision_count(root: Path, slug: str, revision: str) -> int:
    """Count total local R5 production/contract handoffs dispatched in ``revision``."""
    path = _logs(root, slug) / "incidents.yaml"
    count = 0
    for entry in _read_journal(path)["incidents"]:
        stored = entry.get("incident") or {}
        if stored.get("revision") != revision:
            continue
        dispatched = sum(row["outcome"] == "dispatched" for row in entry["attempts"])
        if dispatched:
            previous = incident_from_data(stored)
            if is_local_r5_production(previous):
                count += dispatched
    return count


def record_release(root: Path, slug: str, incident_key: str, why: ReleaseReason, *,
                   source: str | None = None, answer: dict | None = None) -> None:
    with _journal(root, slug) as entries:
        entry = entries.setdefault(incident_key, {"key": incident_key, "incident": None,
                                                  "attempts": [], "releases": [], "decision": None})
        if source and any(item.get("source") == source for item in entry["releases"]):
            return
        release = {"at": _now().isoformat(), "why": why}
        if source:
            release["source"] = source
        if answer:
            release["answer"] = answer
        entry["releases"].append(release)


def _scope_decision(root: Path, slug: str, incident: Incident, role: str | None,
                    writable: Callable[[Target], bool] | None) -> Decision | None:
    path = (incident.target.file or "").replace("\\", "/")
    if path.startswith("/") or ":" in path or ".." in Path(path).parts:
        return Decision("ticket", "Đường dẫn đích nằm ngoài phạm vi sửa được.")
    denied = writable is not None and not writable(incident.target)
    if path.startswith(("src/", "video/", "tools/")) and (denied or incident.klass != "code_defect"):
        return Decision("ticket", "Đích sửa thuộc mã nguồn của xưởng.")
    if (writable is not None or role is not None) and path.startswith(("script/", "evidence/", "explainer/")):
        approval = (root / "projects" / slug / "revisions" / incident.revision
                    / "reviews/medical-approval.yaml")
        if approval.is_file():
            return Decision("ask_doctor", "Đích sửa thuộc nội dung đã khóa ở cổng y khoa.")
    owner = None
    if path.startswith("storyboard/"):
        owner = "storyboard_director"
    elif path.startswith("script/"):
        owner = "writer"
    elif path == "posts/shorts-plan.yaml":
        target = root / "projects" / slug / "revisions" / incident.revision / path
        owner = (
            "editor"
            if incident.station in {"product_review", "revise_product"} and target.is_file()
            else "shorts_producer"
        )
    if denied or (writable is None and role is not None and owner and role != owner):
        if owner and role != owner:
            return Decision("route_to_owner", "Chuyển sự cố đến vai có quyền sửa đích.", owner)
        return Decision("ticket", "Chưa có vai được cấp quyền sửa đích này.")
    return None


def _fault_of_stored(stored: Mapping[str, Any] | None) -> tuple | None:
    if not isinstance(stored, Mapping):
        return None
    target = stored.get("target")
    if not isinstance(target, Mapping):
        return None
    return (stored.get("revision"), stored.get("station"), stored.get("code"), dict(target))


def _fault_entries(entries: Mapping[str, dict], incident: Incident, entry: dict) -> list[dict]:
    fault = incident._fault()
    entry_key = entry.get("key")
    related = [row for row in entries.values() if _fault_of_stored(row.get("incident")) == fault]
    if not any(row is entry or (entry_key is not None and row.get("key") == entry_key) for row in related):
        related.append(entry)
    return related


def _latest_fault_release_at(related_entries: Sequence[dict]) -> datetime | None:
    return max(
        (parsed for row in related_entries for item in row.get("releases", ())
         if (parsed := _parse_iso_utc(item.get("at"))) is not None),
        default=None,
    )


def _eligible_release_entries(
    related_entries: Sequence[dict], entry: dict, incident: Incident, *, why: str | None,
) -> Sequence[dict]:
    if why == "ticket_fixed":
        return related_entries
    if incident.klass == "doctor_decision":
        return (entry,)
    return related_entries


def _pending_fault_release(
    related_entries: Sequence[dict], entry: dict, incident: Incident, *, dispatch: bool,
) -> dict | None:
    dispatched_ats = [
        dt
        for row in related_entries
        for attempt in row.get("attempts", ())
        if attempt.get("outcome") == "dispatched"
        and (dt := _parse_iso_utc(attempt.get("at"))) is not None
    ]
    candidates: list[tuple[datetime, int, dict]] = []
    idx = 0
    for row in related_entries:
        for item in row.get("releases", ()):
            idx += 1
            if item.get("used_at"):
                continue
            eligible = _eligible_release_entries(related_entries, entry, incident, why=item.get("why"))
            if not any(row is cand or (row.get("key") is not None and row.get("key") == cand.get("key"))
                       for cand in eligible):
                continue
            at_dt = _parse_iso_utc(item.get("at"))
            if item.get("why") == "new_evidence" and at_dt is not None and any(d >= at_dt for d in dispatched_ats):
                continue
            candidates.append((at_dt or datetime.min.replace(tzinfo=UTC), idx, item))
    if candidates:
        return max(candidates, key=lambda cand: (cand[0], cand[1]))[2]
    if dispatch:
        ticket_releases: list[tuple[datetime, int, dict]] = []
        idx = 0
        for row in related_entries:
            for item in row.get("releases", ()):
                idx += 1
                if item.get("why") == "ticket_fixed" and (at_dt := _parse_iso_utc(item.get("at"))) is not None:
                    ticket_releases.append((at_dt, idx, item))
        if ticket_releases:
            latest = max(ticket_releases, key=lambda cand: (cand[0], cand[1]))[2]
            if not latest.get("dispatched_at"):
                used = _parse_iso_utc(latest.get("used_at"))
                if used is None or all(
                    (attempt_at := _parse_iso_utc(attempt.get("at"))) is not None and attempt_at < used
                    for row in related_entries
                    for attempt in row.get("attempts", ())
                ):
                    return latest
    return None


def _production_ticket_release(entry: dict) -> dict | None:
    # Older repair workers could consume the release while waking the queue.
    for item in reversed(entry["releases"]):
        if item["why"] != "ticket_fixed" or item.get("dispatched_at"):
            continue
        used = item.get("used_at")
        if not used or all(datetime.fromisoformat(attempt["at"]) < datetime.fromisoformat(used)
                           for attempt in entry["attempts"]):
            return item
    return None


def attempt_release_pending(root: Path, slug: str, incident: Incident, *, ticket_only: bool = False) -> bool:
    path = _logs(root, slug) / "incidents.yaml"
    entries = {item["key"]: item for item in _read_journal(path)["incidents"]}
    entry = _entry(entries, incident)
    related_entries = _fault_entries(entries, incident, entry)
    rel = _pending_fault_release(related_entries, entry, incident, dispatch=True)
    return bool(rel and (not ticket_only or rel.get("why") == "ticket_fixed"))


def ticket_retry_pending(root: Path, slug: str, incident: Incident) -> bool:
    return attempt_release_pending(root, slug, incident, ticket_only=True)


def station_ticket_retry_pending(root: Path, slug: str, revision: str, station: str) -> bool:
    path = _logs(root, slug) / "incidents.yaml"
    entries = {item["key"]: item for item in _read_journal(path)["incidents"]}
    seen_faults: set[str] = set()
    for row in entries.values():
        stored = row.get("incident")
        if not isinstance(stored, Mapping):
            continue
        if stored.get("revision") != revision or stored.get("station") != station:
            continue
        inc = incident_from_data(dict(stored))
        fault_key = canonical_json_hash(list(inc._fault()))
        if fault_key in seen_faults:
            continue
        seen_faults.add(fault_key)
        rel = _pending_fault_release(_fault_entries(entries, inc, row), row, inc, dispatch=True)
        if rel and rel.get("why") == "ticket_fixed":
            return True
    return False


def production_ticket_retry_pending(root: Path, slug: str, key: str) -> bool:
    path = _logs(root, slug) / "incidents.yaml"
    entries = {item["key"]: item for item in _read_journal(path)["incidents"]}
    entry = entries.get(key)
    if entry is None:
        return False
    if entry.get("incident"):
        inc = incident_from_data(entry["incident"])
        rel = _pending_fault_release(_fault_entries(entries, inc, entry), entry, inc, dispatch=True)
    else:
        rel = _pending_fault_release(
            [entry], entry, Incident("", "", "", Target(), "", "code_defect"), dispatch=True,
        )
    return bool(rel and rel.get("why") == "ticket_fixed")


def _policy(incident: Incident, entry: dict, entries: dict[str, dict], now: datetime, *,
            consume: bool = True, dispatch: bool = False,
            production_dispatch: bool = False) -> Decision:
    dispatch = dispatch or production_dispatch
    attempts = entry["attempts"]
    failures = [attempt for attempt in attempts if attempt["outcome"] == "failed"]
    related_entries = _fault_entries(entries, incident, entry)
    release = _pending_fault_release(related_entries, entry, incident, dispatch=dispatch)
    if release is not None:
        if consume:
            _consume_fault_releases(incident, entry, related_entries, now, dispatch=dispatch)
        return Decision("run", "Đã ghi nhận lý do mới cho một lượt xử lý.")
    if incident.target.field in _ACCOUNT_ANSWER_OPTIONS:
        return Decision("ask_doctor", incident.message)
    if incident.code == ILLUSTRATION_DAILY_LIMIT_CODE:
        retry_at = _parse_iso_utc((incident.details or {}).get("retry_at"))
        if retry_at is not None and now < retry_at:
            return Decision("retry_after", incident.message, retry_at=retry_at)
        return Decision("run", "Đã sang ngày mới cho nguồn tạo ảnh.")
    if incident.klass == "transient" and failures:
        if len(failures) > len(_TRANSIENT_BACKOFF):
            return Decision("ticket", "Đã hết lượt thử lại lỗi tạm thời.")
        retry_at = datetime.fromisoformat(failures[-1]["at"]) + timedelta(
            seconds=_TRANSIENT_BACKOFF[len(failures) - 1]
        )
        if now < retry_at:
            return Decision("retry_after", "Chờ hết thời gian nghỉ của lỗi tạm thời.", retry_at=retry_at)
        return Decision("run", "Đã đến hạn thử lại lỗi tạm thời.")
    if incident.klass not in {"deterministic_data", "transient", "content_quality", "doctor_decision"}:
        return Decision("ticket", "Sự cố cần dev lead xử lý kỹ thuật.")
    # The storyboard repair worker budgets actual R5 handoffs by fault, across input hashes.
    if incident.klass == "deterministic_data" and not is_local_r5_production(incident):
        latest_release_at = _latest_fault_release_at(related_entries)
        related_failures = [
            attempt
            for related in related_entries
            if (stored := related.get("incident")) is not None
            for attempt in related["attempts"]
            if (attempt.get("klass") or stored.get("klass")) == "deterministic_data"
            and attempt.get("outcome") == "failed"
            and (
                latest_release_at is None
                or ((attempt_at := _parse_iso_utc(attempt.get("at"))) is not None
                    and attempt_at > latest_release_at)
            )
        ]
        if len(related_failures) >= _MAX_TECHNICAL_ATTEMPTS:
            return Decision("ticket", "Đã hết ngân sách xử lý kỹ thuật cho đích này.")
    if (failures or any(item.get("outcome") == "dispatched" for item in attempts)
            or any(item.get("used_at") for item in entry["releases"])):
        return Decision("skip_no_change", "Sự cố đã được xử lý với cùng đầu vào.")
    if incident.klass == "doctor_decision":
        return Decision("ask_doctor", "Sự cố cần quyết định chuyên môn của bác sĩ.")
    return Decision("run", "Đủ điều kiện để xử lý sự cố.")


def _bind_illustration_account_answer(
    root: Path, slug: str, incident: Incident, entry: dict, *, clear_block: bool = False,
) -> None:
    """Turn the doctor's account answer into one release (illustration source or agent CLI account)."""
    options = _ACCOUNT_ANSWER_OPTIONS.get(incident.target.field)
    if options is None:
        return
    from healthvideo.workflows.doctor_questions import history

    for question in reversed(history(root, slug)):
        if question.get("status") != "answered" or question.get("incident_key") != incident.key():
            continue
        answer = question.get("answer") or {}
        if (answer.get("option_id") in options
                and not any(row.get("source") == question["id"] for row in entry["releases"])):
            entry["releases"].append({
                "at": answer["at"], "why": "doctor_decision", "source": question["id"], "answer": answer,
            })
        if clear_block and incident.target.field == AGENT_ACCOUNT_FIELD and answer.get("option_id") in options:
            from healthvideo.agents import clear_account_block

            details = incident.details or {}
            clear_account_block(
                root, str(details.get("cli") or ""),
                answered_at=_parse_iso_utc(answer.get("at")),
                blocked_at=str(details.get("blocked_at") or "") or None,
            )
        return


def preview_decision(
    root: Path, slug: str, incident: Incident, *,
    role: str | None = None,
    writable: Callable[[Target], bool] | None = None,
    missing_inputs: Sequence[str] = (),
    now: datetime | None = None,
    dispatch: bool = False,
    production_dispatch: bool = False,
) -> Decision:
    """Inspect retry eligibility without spending a release during a dashboard poll."""
    if missing_inputs:
        return Decision("wait_dependency", "Còn thiếu đầu vào bắt buộc.", missing=tuple(missing_inputs))
    if (scoped := _scope_decision(root, slug, incident, role, writable)) is not None:
        return scoped
    path = _logs(root, slug) / "incidents.yaml"
    entries = {item["key"]: item for item in _read_journal(path)["incidents"]}
    entry = _entry(entries, incident)
    _bind_illustration_account_answer(root, slug, incident, entry)
    return _policy(
        incident, entry, entries, now or _now(),
        consume=False, dispatch=dispatch or production_dispatch,
    )


def _consume_fault_releases(incident: Incident, entry: dict, related_entries: Sequence[dict],
                            at: datetime, *, dispatch: bool, tickets_only: bool = False) -> None:
    # Coalesce all eligible releases available at the start of this attempt.
    for row in related_entries:
        for item in row["releases"]:
            if (item["why"] != "ticket_fixed" and tickets_only
                    or item["why"] == "ticket_fixed" and not dispatch
                    or (_parse_iso_utc(item.get("at")) or at) > at):
                continue
            eligible = _eligible_release_entries(related_entries, entry, incident, why=item["why"])
            if row in eligible:
                item.setdefault("used_at", at.isoformat())
                if item["why"] == "ticket_fixed":
                    item.setdefault("dispatched_at", at.isoformat())


def _consume_station_tickets(entries: dict[str, dict], incident: Incident, at: datetime) -> None:
    for row in entries.values():
        stored = row.get("incident") or {}
        if stored.get("revision") != incident.revision or stored.get("station") != incident.station:
            continue
        prior = incident_from_data(stored)
        related = _fault_entries(entries, prior, row)
        release = _pending_fault_release(related, row, prior, dispatch=True)
        if release and release["why"] == "ticket_fixed":
            _consume_fault_releases(prior, row, related, at, dispatch=True, tickets_only=True)


def record_agent_result(root: Path, slug: str, incident: Incident, started: datetime) -> None:
    """Settle releases under the incident claim once the agent has returned a result."""
    with _journal(root, slug) as entries:
        entry = _entry(entries, incident)
        related = _fault_entries(entries, incident, entry)
        if _pending_fault_release(related, entry, incident, dispatch=True):
            _consume_fault_releases(incident, entry, related, started, dispatch=True)
        _consume_station_tickets(entries, incident, started)
        entry["attempts"].append({"at": max(started, _now()).isoformat(), "outcome": "agent_result"})


def dispatch_decide(
    root: Path, slug: str, incident: Incident, *,
    role: str | None = None,
    writable: Callable[[Target], bool] | None = None,
    missing_inputs: Sequence[str] = (),
    now: datetime | None = None,
    consume_station_tickets: bool = False,
    defer_release: bool = False,
) -> Decision:
    return _decide(
        root, slug, incident, role=role, writable=writable, missing_inputs=missing_inputs,
        now=now, dispatch=True, consume_station_tickets=consume_station_tickets, defer_release=defer_release,
    )


def decide(root: Path, slug: str, incident: Incident, *, role: str | None = None,
           writable: Callable[[Target], bool] | None = None,
           missing_inputs: Sequence[str] = ()) -> Decision:
    return _decide(root, slug, incident, role=role, writable=writable, missing_inputs=missing_inputs, dispatch=False)


def _decide(root: Path, slug: str, incident: Incident, *, role: str | None = None,
            writable: Callable[[Target], bool] | None = None,
            missing_inputs: Sequence[str] = (), now: datetime | None = None,
            dispatch: bool = False, production_dispatch: bool = False,
            consume_station_tickets: bool = False, defer_release: bool = False) -> Decision:
    now = now or _now()
    dispatch = dispatch or production_dispatch
    with _journal(root, slug) as entries:
        entry = _entry(entries, incident)
        previous = entry.get("decision") if isinstance(entry.get("decision"), dict) else None
        if missing_inputs:
            decision = Decision("wait_dependency", "Còn thiếu đầu vào bắt buộc.",
                                missing=tuple(missing_inputs))
        else:
            _bind_illustration_account_answer(root, slug, incident, entry, clear_block=True)
            decision = _scope_decision(root, slug, incident, role, writable) or _policy(
                incident, entry, entries, now, consume=not defer_release, dispatch=dispatch
            )
        if dispatch and decision.action == "run" and not missing_inputs:
            stamp = now.isoformat()
            for row in entries.values():
                stored = row.get("incident")
                if not isinstance(stored, Mapping):
                    continue
                if stored.get("revision") != incident.revision or stored.get("station") != incident.station:
                    continue
                row_dec = row.get("decision")
                if (
                    row.get("key") != entry.get("key")
                    and isinstance(row_dec, dict)
                    and row_dec.get("action") == "wait_dependency"
                ):
                    rel_count = row_dec.get("releases_count")
                    if len(row["releases"]) <= (rel_count if isinstance(rel_count, int) else 0):
                        row["releases"].append({
                            "at": stamp,
                            "why": "input_changed",
                            "source": f"station_dispatched:{incident.station}",
                        })
                        row_dec["resolved_at"] = stamp
                        row_dec["resolved_reason"] = "station_dispatched"
            if consume_station_tickets and not defer_release:
                _consume_station_tickets(entries, incident, now)
        attempts_count = len(entry["attempts"])
        releases_count = len(entry["releases"])
        normal_produce_dispatch = (
            incident.station in {"produce", "submit_medical", "submit_video"}
            and incident.code == "dispatch"
            and decision.action == "run"
            and not entry["releases"]
            and all(attempt.get("outcome") == "submitted" for attempt in entry["attempts"])
        )
        duplicate_idle = (
            decision.action in _IDLE_DECISION_ACTIONS
            and previous is not None
            and previous.get("action") == decision.action
            and previous.get("attempts_count") == attempts_count
            and previous.get("releases_count") == releases_count
        )
        entry["decision"] = {
            **asdict(decision),
            "missing": list(decision.missing),
            "retry_at": decision.retry_at.isoformat() if decision.retry_at else None,
            "attempts_count": attempts_count,
            "releases_count": releases_count,
        }
    if not duplicate_idle and not normal_produce_dispatch:
        path = root / ACTIVITY_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps({"at": now.isoformat(), "slug": slug, "step": incident.station,
                           "event": "incident_decision", "incident_key": incident.key(),
                           "action": decision.action, "reason": decision.reason}, ensure_ascii=False)
        with path.open("ab", buffering=0) as stream:
            stream.write((line + os.linesep).encode("utf-8"))
    return decision


@contextmanager
def claim_incident(root: Path, slug: str, incident_key: str) -> Iterator[bool]:
    """Hold a process lock across the decision, work and attempt recording."""
    if not re.fullmatch(r"[0-9a-f]{64}", incident_key):
        raise ValueError("Khóa sự cố không hợp lệ.")
    _logs(root, slug)
    # Keep locks short on Windows, including in nested worktrees.
    lock_id = canonical_json_hash([slug, incident_key])[:24]
    with _lock(root / "cache/incidents" / lock_id, wait=False) as claimed:
        yield claimed


def _ticket_directory(root: Path) -> Path:
    return root / "topics/dev-tickets"


def read_ticket(root: Path, ticket_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", ticket_id):
        raise ValueError("Mã phiếu kỹ thuật không hợp lệ.")
    path = _ticket_directory(root) / f"{ticket_id}.yaml"
    if path.is_symlink():
        raise ValueError("Đường dẫn phiếu kỹ thuật không hợp lệ.")
    ticket = read_yaml(path)
    if not ticket.get("incident_key"):
        legacy = Incident(str(ticket.get("revision") or ""), str(ticket.get("station") or "repair"),
                          legacy_incident(str(ticket.get('cause') or ticket_id)).identity,
                          Target(), "", "code_defect")
        ticket = {**asdict(legacy), **ticket, "target": asdict(legacy.target),
                  "incident_key": legacy.key(), "legacy": True}
    opened_at = ticket.get("opened_at") or ticket.get("created_at")
    if isinstance(opened_at, datetime):
        opened_at = opened_at.isoformat()
    return {**ticket, "id": ticket_id, "status": ticket.get("status") or "open",
            "opened_at": str(opened_at) if opened_at else None}


def open_tickets(root: Path) -> list[dict[str, Any]]:
    return [
        ticket for path in sorted(_ticket_directory(root).glob("*.yaml"))
        if not path.is_symlink() and (ticket := read_ticket(root, path.stem))["status"] == "open"
    ]


_TICKET_PNG = re.compile(r"(?<![\w./\\-])assets/(?:[\w-]+/)*[\w.-]+\.png(?![\w./\\-])")


def ticket_asset_paths(ticket: dict) -> list[str]:
    if ticket.get("station") != "produce" or ticket.get("code") != "needs_asset.visual_exhausted":
        return []
    if "asset_baseline" in ticket:
        return sorted(ticket["asset_baseline"])
    paths = _TICKET_PNG.findall(str(ticket.get("cause") or ""))
    return sorted(set(paths).union(path for path in ticket.get("files", ()) if _TICKET_PNG.fullmatch(path)))


def replacement_asset_paths(text: str) -> set[str]:
    return set(_TICKET_PNG.findall(text))


def _ticket_asset_root(root: Path, ticket: dict) -> Path:
    from healthvideo.storage.project_layout import resolve_project_layout

    project = root / "projects" / ticket["slug"]
    layout = resolve_project_layout(project)
    expected = project.parent.resolve() / project.name / "revisions" / ticket["revision"]
    if layout.manifest.active_revision != ticket["revision"] or layout.artifact_root.resolve() != expected:
        raise ValueError("Phiếu dựng hình cần đúng revision hiện hành của dự án.")
    return layout.artifact_root


def _manifest_recipe(row: dict) -> str | None:
    if row.get("prompt") is None or row.get("seed") is None:
        return None
    return canonical_json_hash([row["prompt"], row["seed"]])


def _ticket_asset_evidence(revision: Path, paths: Sequence[str]) -> dict[str, dict]:
    from healthvideo.workflows.visual_review import _safe_path

    manifest = _safe_path(revision, "assets/asset-manifest.yaml")
    records = {row["path"]: row for row in read_yaml(manifest).get("assets", ())} if manifest.is_file() else {}
    result = {}
    for name in paths:
        if not _TICKET_PNG.fullmatch(name):
            raise ValueError("Đường dẫn PNG trên phiếu dựng hình không hợp lệ.")
        png = _safe_path(revision, name)
        sidecar = _safe_path(revision, str(Path(name).with_suffix(".flux.json").as_posix()))
        png_sha = sha256_file(png) if png.is_file() else None
        recipe_sha = None
        recipe_mtime = None
        if sidecar.is_file():
            try:
                recipe = json.loads(sidecar.read_text(encoding="utf-8"))
            except (UnicodeError, json.JSONDecodeError):
                recipe = None
            if isinstance(recipe, dict) and png_sha and recipe.get("sha256") == png_sha:
                digest = recipe.get("recipe_sha256")
                if isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest):
                    recipe_sha = digest
                    recipe_mtime = sidecar.stat().st_mtime
        result[name] = {
            "png": png_sha, "sidecar": recipe_sha, "manifest": _manifest_recipe(records.get(name, {})),
            "png_mtime": png.stat().st_mtime if png_sha else None,
            "sidecar_mtime": recipe_mtime,
            "manifest_mtime": manifest.stat().st_mtime if name in records else None,
        }
    return result


def _asset_ticket_fix(root: Path, ticket: dict, paths: list[str]) -> str:
    from healthvideo.workflows import visual_review

    revision = _ticket_asset_root(root, ticket)
    current = _ticket_asset_evidence(revision, paths)
    baseline = ticket.get("asset_baseline")
    prior = {}
    opened = None
    if baseline is None:
        if ticket["opened_at"]:
            opened = datetime.fromisoformat(ticket["opened_at"])
        if opened is None or opened.utcoffset() is None:
            raise ValueError("Phiếu dựng hình cũ thiếu thời điểm mở kèm múi giờ.")
        index = visual_review._safe_path(revision, visual_review.CANDIDATES)
        if index.is_file():
            prior = {row["path"]: row for row in read_yaml(index).get("assets", ())}
    replacements = {}
    missing = []
    verified = {}
    for name, evidence in current.items():
        if baseline is None:
            old = prior.get(name, {})
            old_recipe = _manifest_recipe({**old, "prompt": old.get("recipe_prompt", old.get("prompt"))})
            changed = {
                key for key in ("png", "sidecar", "manifest")
                if evidence[key] and evidence[f"{key}_mtime"] > opened.timestamp()
            }
            if evidence["png"] in {candidate.get("sha256") for candidate in old.get("candidates", ())}:
                changed.discard("png")
            if old_recipe is None or old_recipe == evidence["manifest"]:
                changed.discard("manifest")
        else:
            changed = {key for key in ("png", "sidecar", "manifest")
                       if evidence[key] and evidence[key] != baseline[name].get(key)}
        if not changed or not evidence["png"]:
            missing.append(name)
        else:
            replacements[name] = evidence["png"] if changed & {"png", "sidecar"} else None
            verified[name] = {key: evidence[key] for key in sorted(changed)}
    if missing:
        raise ValueError("Chưa có bằng chứng thay hình sau khi mở phiếu: " + ", ".join(missing))
    for name, sha in replacements.items():
        if isinstance(sha, str):
            visual_review.store_ticket_replacement_png(
                revision, visual_review._safe_path(revision, name), sha,
            )
    visual_review.queue_ticket_replacements(revision, replacements)
    ticket["asset_fix_evidence"] = verified
    return "assets:" + ",".join(current[name]["png"] for name in paths)


_GENERIC_TICKET_CAUSES = frozenset({
    "",
    "Đã hết ngân sách xử lý kỹ thuật cho đích này.",
    "Đã hết lượt thử lại lỗi tạm thời.",
    "Sự cố cần dev lead xử lý kỹ thuật.",
})


def _ticket_target_sha256(root: Path, slug: str, revision: str, target_file: str | None) -> str | None:
    """Capture baseline SHA-256 of an existing in-revision target file when opening a ticket."""
    if not slug or not revision or not target_file:
        return None
    rel = str(target_file).replace("\\", "/").strip().lstrip("./")
    if not rel or rel.startswith("/") or ":" in rel or ".." in Path(rel).parts:
        return None
    rev_root = (root / "projects" / slug / "revisions" / revision).resolve()
    if not rev_root.is_dir():
        return None
    candidate = (rev_root / rel).resolve()
    try:
        if not candidate.is_relative_to(rev_root) or candidate.is_symlink() or not candidate.is_file():
            return None
        return sha256_file(candidate)
    except OSError:
        return None


def notify_repair_inbox(root: Path, ticket: dict) -> Path | None:
    """Write a short Vietnamese inbox note for a code_defect dev ticket."""
    from healthvideo.project_codes import project_codes
    from healthvideo.workflows import dev_loop

    slug = str(ticket.get("slug") or "").strip()
    incident_key = str(ticket.get("incident_key") or "").strip()
    ticket_id = str(ticket.get("id") or "").strip()
    if not ticket_id and slug and incident_key:
        ticket_id = f"{slug}-{incident_key[:12]}"
    suffix = ticket_id[-12:]
    if not ticket_id or not suffix:
        return None

    inbox_dir = root / "topics/inbox/factory-errors"
    done_dir = inbox_dir / "done"
    try:
        for folder in (inbox_dir, done_dir):
            if folder.is_dir():
                for entry in folder.iterdir():
                    if suffix in entry.name:
                        return None

        label = slug or "unknown"
        if slug:
            try:
                label = project_codes(root).get(slug) or slug
            except (OSError, ValueError):
                label = slug

        stamp = _now().astimezone().strftime("%Y%m%d-%H%M")
        note_path = inbox_dir / f"{stamp}-{label}-{suffix}.md"

        revision = str(ticket.get("revision") or "").strip()
        station = str(ticket.get("station") or "").strip()
        code = str(ticket.get("code") or "").strip()
        cause = str(ticket.get("cause") or "").strip()
        raw_files = ticket.get("files") or ()
        files = [str(item).strip() for item in raw_files if str(item).strip()]
        files_text = ", ".join(f"`{item}`" for item in files) if files else "(chưa ghi)"

        diag_rel: str | None = None
        if slug:
            diag_path = dev_loop.diag_path_for_ticket(root, ticket)
            if diag_path.is_file() and not diag_path.is_symlink():
                try:
                    diag_rel = diag_path.relative_to(root).as_posix()
                except ValueError:
                    diag_rel = None

        lines = [
            f"# Phiếu dev `{ticket_id}`",
            "",
            f"- Ticket ID: `{ticket_id}`",
            f"- Dự án: `{label}` (slug: `{slug}`)" if label != slug else f"- Slug: `{slug}`",
            f"- Revision: `{revision}`",
            f"- Station: `{station}`",
            f"- Code: `{code}`",
            f"- Nguyên nhân: {cause}",
            f"- Files: {files_text}",
        ]
        if diag_rel:
            lines.append(f"- Chẩn đoán: `{diag_rel}`")
        lines.extend([
            "",
            f"Kiểm `topics/dev-tickets/{ticket_id}.yaml`; nếu đã `fixed`/`obsolete` thì chuyển file này vào `done/`.",
            "",
        ])

        inbox_dir.mkdir(parents=True, exist_ok=True)
        note_path.write_text("\n".join(lines), encoding="utf-8")
        return note_path
    except OSError:
        return None


def open_ticket(root: Path, slug: str, incident: Incident, *, cause: str,
                files: Sequence[str] = ()) -> Path:
    from healthvideo.workflows import app_update

    _logs(root, slug)
    directory = _ticket_directory(root)
    key = incident.key()
    ticket_id = f"{slug}-{key[:12]}"
    path = directory / f"{ticket_id}.yaml"
    raw_hash = app_update.startup_version().get("hash")
    code_version = (str(raw_hash).strip() or None) if raw_hash else None
    with _lock(directory / ".tickets-lock"):
        existing = read_ticket(root, ticket_id) if path.is_file() else None
        if existing is None:
            existing = next((ticket for ticket in open_tickets(root)
                             if ticket.get("slug") == slug and ticket["incident_key"] == key), None)
            if existing is not None:
                path = directory / f"{existing['id']}.yaml"
        if existing and existing["incident_key"] != key:
            raise ValueError("Trùng mã phiếu kỹ thuật.")
        if existing and existing["status"] in {"open", "wontfix"}:
            payload = {k: v for k, v in existing.items() if k != "id"}
            if existing["status"] == "open":
                existing_cause = str(existing.get("cause") or "").strip()
                new_cause = str(cause or "").strip()
                if (
                    new_cause
                    and new_cause not in _GENERIC_TICKET_CAUSES
                    and (
                        existing_cause in _GENERIC_TICKET_CAUSES
                        or existing_cause == str(existing.get("code") or "").strip()
                    )
                ):
                    payload["cause"] = cause
                if incident.klass == "code_defect":
                    payload["klass"] = "code_defect"
        else:
            previous_fixes = list(existing.get("previous_fixes", [])) if existing else []
            if existing:
                previous_fixes.append({k: existing.get(k)
                                       for k in ("status", "opened_at", "fixed_at", "fixed_by", "cause")})
            payload = {"incident_key": key, "slug": slug, "revision": incident.revision,
                       "station": incident.station, "code": incident.code, "target": asdict(incident.target),
                       "input_hash": incident.input_hash, "klass": incident.klass, "cause": cause,
                       "code_version": code_version,
                       "status": "open", "opened_at": _now().isoformat(), "fixed_at": None, "fixed_by": None,
                       "previous_fixes": previous_fixes}
            if target_sha := _ticket_target_sha256(root, slug, incident.revision, incident.target.file):
                payload["target_sha256"] = target_sha
        payload["evidence"] = sorted(set((existing or {}).get("evidence", [])).union(incident.evidence))
        payload["files"] = sorted(set((existing or {}).get("files", [])).union(files))
        if (incident.details or {}).get("findings"):
            payload["details"] = incident.details
        created_or_reopened = existing is None or existing["status"] not in {"open", "wontfix"}
        if created_or_reopened and (paths := ticket_asset_paths(payload)):
            revision = _ticket_asset_root(root, payload)
            payload["asset_baseline"] = {
                name: {key: value for key, value in row.items() if not key.endswith("_mtime")}
                for name, row in _ticket_asset_evidence(revision, paths).items()
            }
        write_yaml_atomic(path, payload)
    if created_or_reopened and payload.get("klass") == "code_defect":
        from healthvideo.workflows import dev_loop

        ticket = {**payload, "id": path.stem}
        if not dev_loop.is_doctor_decision_ticket(ticket):
            notify_repair_inbox(root, ticket)
    return path


def _active_revision_for_project(root: Path, slug: str) -> str:
    project_yaml = root / "projects" / slug / "project.yaml"
    if not project_yaml.is_file():
        raise ValueError(f"Không tìm thấy hồ sơ dự án: {project_yaml}")
    manifest = read_yaml(project_yaml)
    raw_rev = manifest.get("active_revision", manifest.get("revision")) if isinstance(manifest, Mapping) else None
    if raw_rev is None:
        raise ValueError(f"Dự án {slug} chưa có active_revision.")
    return f"{raw_rev:03d}" if type(raw_rev) is int else str(raw_rev).strip()


def open_ticket_for_hold(root: Path, slug: str) -> str:
    """Open (or reuse) a dev ticket for the project's active hold incident when policy requires ``ticket``."""
    from healthvideo.workflows import holds

    _logs(root, slug)
    active_revision = _active_revision_for_project(root, slug)
    hold_path = holds.path_for(root, slug)
    incident: Incident | None = None
    for section in ("production", "block"):
        record = holds.read(hold_path, section)
        if isinstance(record, Mapping) and isinstance(record.get("incident"), Mapping):
            candidate = incident_from_data(dict(record["incident"]))
            if candidate.revision == active_revision:
                incident = candidate
                break
    if incident is None:
        raise ValueError(f"Không có hold sự cố hiện hành ở revision {active_revision} cho dự án {slug}.")
    decision = preview_decision(root, slug, incident, dispatch=True)
    if decision.action != "ticket":
        raise ValueError(
            f"Sự cố hiện hành có quyết định '{decision.action}' (không phải 'ticket'): {decision.reason}"
        )
    key = incident.key()
    existing = next(
        (ticket for ticket in open_tickets(root) if ticket.get("slug") == slug and ticket["incident_key"] == key),
        None,
    )
    if existing is not None:
        return str(existing["id"])
    cause = incident.message or decision.reason
    files = (incident.target.file,) if incident.target.file else ()
    path = open_ticket(root, slug, incident, cause=cause, files=files)
    return path.stem


def _canonical_target_dict(raw: object) -> dict[str, str | None]:
    if not isinstance(raw, Mapping):
        return asdict(Target())
    return {
        "file": str(raw.get("file")) if raw.get("file") is not None else None,
        "scene": str(raw.get("scene")) if raw.get("scene") is not None else None,
        "shot": str(raw.get("shot")) if raw.get("shot") is not None else None,
        "clip": str(raw.get("clip")) if raw.get("clip") is not None else None,
        "field": str(raw.get("field")) if raw.get("field") is not None else None,
    }


def _block_matches_ticket(
    block: Mapping[str, Any],
    ticket: Mapping[str, Any],
    *,
    ticket_keys: set[str],
    extra_block_clear: Callable[[Mapping[str, Any]], bool] | None = None,
) -> bool:
    if extra_block_clear is not None and extra_block_clear(block):
        return True
    inc = block.get("incident")
    if not isinstance(inc, Mapping):
        return False
    try:
        block_key = incident_from_data(dict(inc)).key()
    except (KeyError, TypeError, ValueError):
        block_key = ""
    if block_key and block_key in ticket_keys:
        return True
    t_code = str(ticket.get("code") or "").strip().removeprefix("auto_resolution.")
    b_code = str(inc.get("code") or "").strip().removeprefix("auto_resolution.")
    if not t_code or not b_code or t_code != b_code:
        return False
    t_rev = str(ticket.get("revision") or "").strip()
    b_rev = str(inc.get("revision") or "").strip()
    if t_rev and b_rev and t_rev != b_rev:
        return False
    t_station = str(ticket.get("station") or "").strip()
    b_station = str(inc.get("station") or "").strip()
    if t_station and b_station and t_station != b_station:
        return False
    return _canonical_target_dict(inc.get("target")) == _canonical_target_dict(ticket.get("target"))


def clear_ticket_holds(
    root: Path,
    ticket: Mapping[str, Any],
    *,
    status: str | None = None,
    reason: str = "",
    clear_block: bool = True,
    extra_block_clear: Callable[[Mapping[str, Any]], bool] | None = None,
    now: datetime | None = None,
) -> dict[str, bool]:
    """Atomically clear or transition holds/blocks pointing to a closed/obsolete/superseded ticket.

    Single shared cleanup routine used across ``mark_ticket_obsolete``, ``mark_ticket_superseded``,
    ``close_ticket``, and ``repair_service.reconcile_closed_ticket_holds``.
    Never alters ``paused.yaml``, ``project.yaml``, review budgets, gate approvals, or PINs.
    """
    from healthvideo.workflows import holds

    cleared = {"repair": False, "dispatch": False, "block": False}
    slug = str(ticket.get("slug") or "").strip()
    ticket_id = str(ticket.get("id") or "").strip()
    if not slug or slug == "system" or not ticket_id:
        return cleared
    try:
        logs_dir = _logs(root, slug)
    except ValueError:
        return cleared
    hold_path = holds.path_for(root, slug)
    if not (
        hold_path.is_file()
        or (logs_dir / holds.LEGACY["repair"]).is_file()
        or (logs_dir / holds.LEGACY["block"]).is_file()
    ):
        return cleared

    effective_status = str(status or ticket.get("status") or "").strip()
    ticket_keys = {
        str(k).strip()
        for k in (ticket.get("incident_key"), ticket.get("release_incident_key"))
        if str(k or "").strip()
    }
    t_rev = str(ticket.get("revision") or "").strip()
    stamp = (now or _now()).isoformat()

    with holds.edit(hold_path) as ledger:
        dispatch_row = ledger.get("dispatch")
        if isinstance(dispatch_row, Mapping):
            exit_info = dispatch_row.get("exit") if isinstance(dispatch_row.get("exit"), Mapping) else {}
            exit_ticket = str(exit_info.get("ticket") or "").strip()
            disp_key = str(dispatch_row.get("incident_key") or "").strip()
            if (
                (exit_ticket and exit_ticket == ticket_id)
                or (dispatch_row.get("kind") == "await_dev" and disp_key and disp_key in ticket_keys)
            ):
                ledger.pop("dispatch", None)
                cleared["dispatch"] = True

        repair_row = ledger.get("repair")
        if isinstance(repair_row, Mapping) and repair_row.get("phase") not in {"resolved", "validated"}:
            dev_ticket_ref = str(repair_row.get("dev_ticket") or "").strip()
            dev_ticket_stem = Path(dev_ticket_ref).stem if dev_ticket_ref else ""
            rec_key = str(repair_row.get("incident_key") or "").strip()
            points_to_ticket = (
                (dev_ticket_stem and dev_ticket_stem == ticket_id)
                or (
                    rec_key
                    and rec_key in ticket_keys
                    and (repair_row.get("phase") == "awaiting_dev" or effective_status == "superseded")
                )
            )
            if points_to_ticket:
                if effective_status == "fixed":
                    updated_repair = dict(repair_row)
                    updated_repair["phase"] = "retry_requested"
                    updated_repair["retry_requested_at"] = stamp
                    updated_repair.pop("dev_ticket", None)
                    updated_repair["resolved_ticket"] = ticket_id
                    if ticket.get("fixed_by"):
                        updated_repair["fixed_by"] = str(ticket["fixed_by"])
                    ledger["repair"] = updated_repair
                else:
                    existing_sup = (
                        list(repair_row.get("superseded_tickets") or ())
                        if isinstance(repair_row.get("superseded_tickets"), list)
                        else []
                    )
                    existing_clr = (
                        list(repair_row.get("cleared_tickets") or ())
                        if isinstance(repair_row.get("cleared_tickets"), list)
                        else []
                    )
                    resolved_record: dict[str, Any] = {
                        "revision": str(repair_row.get("revision") or t_rev),
                        "attempts": int(repair_row.get("attempts") or 0),
                        "phase": "resolved",
                        "resolved_at": stamp,
                        "resolved_reason": reason or f"ticket_{effective_status or 'closed'}",
                        "cleared_tickets": sorted(set(existing_clr) | {ticket_id}),
                    }
                    if effective_status == "superseded":
                        resolved_record["superseded_tickets"] = sorted(set(existing_sup) | {ticket_id})
                    for preserve_key in ("attempts_before_incident", "playbook_auto_counts"):
                        if preserve_key in repair_row:
                            resolved_record[preserve_key] = repair_row[preserve_key]
                    ledger["repair"] = resolved_record
                cleared["repair"] = True

        if clear_block:
            block_row = ledger.get("block")
            if isinstance(block_row, Mapping) and _block_matches_ticket(
                block_row,
                ticket,
                ticket_keys=ticket_keys,
                extra_block_clear=extra_block_clear,
            ):
                ledger.pop("block", None)
                cleared["block"] = True

    return cleared


def mark_ticket_obsolete(
    root: Path,
    ticket_id: str,
    *,
    reason: str = "",
    clear_block: bool = True,
) -> dict[str, Any]:
    """Mark an open ticket obsolete and clear matching dev holds/blocks in the same operation."""
    directory = _ticket_directory(root)
    with _lock(directory / ".tickets-lock"):
        ticket = read_ticket(root, ticket_id)
        _logs(root, ticket.get("slug") or "")
        if ticket["status"] == "open":
            ticket["status"] = "obsolete"
            ticket["obsolete_at"] = _now().isoformat()
            if reason:
                ticket["obsolete_reason"] = reason
            write_yaml_atomic(
                directory / f"{ticket_id}.yaml",
                {k: v for k, v in ticket.items() if k != "id"},
            )
    if ticket.get("status") == "obsolete":
        clear_ticket_holds(
            root,
            ticket,
            status="obsolete",
            reason=reason or str(ticket.get("obsolete_reason") or "ticket_obsolete"),
            clear_block=clear_block,
        )
    return ticket


def mark_ticket_superseded(
    root: Path,
    ticket_id: str,
    *,
    reason: str,
    evidence: Sequence[str] = (),
    clear_block: bool = True,
    extra_block_clear: Callable[[Mapping[str, Any]], bool] | None = None,
) -> dict[str, Any]:
    """Mark an open ticket superseded and clear matching dev holds/blocks in the same operation."""
    directory = _ticket_directory(root)
    with _lock(directory / ".tickets-lock"):
        ticket = read_ticket(root, ticket_id)
        _logs(root, ticket.get("slug") or "")
        if ticket["status"] == "open":
            ticket["status"] = "superseded"
            ticket["superseded_at"] = _now().isoformat()
            ticket["superseded_reason"] = str(reason or "input_changed").strip()
            ticket["superseded_evidence"] = [str(item) for item in evidence if str(item).strip()]
            write_yaml_atomic(
                directory / f"{ticket_id}.yaml",
                {k: v for k, v in ticket.items() if k != "id"},
            )
    if ticket.get("status") == "superseded":
        clear_ticket_holds(
            root,
            ticket,
            status="superseded",
            reason=str(ticket.get("superseded_reason") or reason or "input_changed"),
            clear_block=clear_block,
            extra_block_clear=extra_block_clear,
        )
    return ticket


def _populate_ticket_incident(entry: dict, ticket: Mapping[str, Any]) -> None:
    if (
        entry.get("incident") is None
        and ticket.get("revision") is not None
        and ticket.get("station") is not None
        and ticket.get("code") is not None
        and isinstance(ticket.get("target"), Mapping)
    ):
        entry["incident"] = {
            "revision": str(ticket["revision"]),
            "station": str(ticket["station"]),
            "code": str(ticket["code"]),
            "target": dict(ticket["target"]),
            "input_hash": str(ticket.get("input_hash") or ""),
            "klass": str(ticket.get("klass") or "code_defect"),
            "message": str(ticket.get("cause") or ""),
            "evidence": list(ticket.get("evidence") or ()),
            **({"details": ticket["details"]} if ticket.get("details") else {}),
        }


def ticket_incident(ticket: Mapping[str, Any]) -> Incident | None:
    entry: dict[str, Any] = {}
    _populate_ticket_incident(entry, ticket)
    return incident_from_data(entry["incident"]) if entry else None


def _record_ticket_release(root: Path, ticket: dict[str, Any]) -> None:
    source = f"{ticket['id']}:{ticket['fixed_at']}"
    key = ticket.get("release_incident_key") or ticket["incident_key"]
    with _journal(root, ticket["slug"]) as entries:
        entry = entries.setdefault(key, {
            "key": key, "incident": None, "attempts": [], "releases": [], "decision": None,
        })
        _populate_ticket_incident(entry, ticket)
        if not any(release.get("source") == source for release in entry["releases"]):
            entry["releases"].append({"at": ticket["fixed_at"], "why": "ticket_fixed", "source": source, "commit": ticket["fixed_by"]})


_RUNTIME_CODE_PREFIXES = ("src/", "video/src/", "tools/", "profiles/", ".agents/")


def _commit_changed_files(root: Path, commit: str) -> list[str] | None:
    """Return POSIX relative paths changed in ``commit``, or ``None`` if git metadata is unavailable."""
    if not (root / ".git").exists():
        return None
    try:
        result = subprocess.run(
            [
                "git", "-c", "core.quotepath=false",
                "diff-tree", "--no-commit-id", "--name-only", "-r", "--root", "-m", "--first-parent", commit,
            ],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return [line.strip().replace("\\", "/") for line in result.stdout.splitlines() if line.strip()]


def close_ticket(
    root: Path, ticket_id: str, *, commit: str | None = None, assets: bool = False, env: bool = False,
) -> None:
    if sum((commit is not None, assets, env)) != 1:
        raise ValueError("Chọn đúng một tùy chọn trong --commit, --assets và --env.")
    if commit is not None and not re.fullmatch(r"[0-9a-fA-F]{7,40}", commit):
        raise ValueError("Cần mã commit Git từ 7 đến 40 ký tự hex.")
    commit = (commit or "").lower()
    directory = _ticket_directory(root)
    with _lock(directory / ".tickets-lock"):
        ticket = read_ticket(root, ticket_id)
        _logs(root, ticket.get("slug") or "")
        if ticket["status"] in {"obsolete", "superseded"}:
            raise ValueError(f"Phiếu kỹ thuật đã lỗi thời ({ticket['status']}), không thể đóng.")
        paths = ticket_asset_paths(ticket)
        if assets and not paths:
            raise ValueError("Tùy chọn --assets yêu cầu phiếu dựng hình có tên PNG cụ thể.")
        if paths and not assets:
            raise ValueError("Dùng --assets để đóng phiếu dựng hình này.")
        fixed_by = str(ticket.get("fixed_by") or "")
        if ticket["status"] == "open":
            if commit:
                opened_on = str(ticket.get("code_version") or "").lower()
                if opened_on and (opened_on.startswith(commit) or commit.startswith(opened_on)):
                    raise ValueError("Cần commit mới để thử lại bước produce.")
                for fix in ticket.get("previous_fixes", ()):
                    previous = str(fix.get("fixed_by") or "").lower()
                    if previous and (previous.startswith(commit) or commit.startswith(previous)):
                        raise ValueError("Commit này đã cấp một lượt thử cho phiếu.")
                changed_files = _commit_changed_files(root, commit)
                if changed_files is not None and not any(
                    path.startswith(_RUNTIME_CODE_PREFIXES) for path in changed_files
                ):
                    raise ValueError("Commit chỉ sửa tài liệu hoặc test, không sửa mã chạy của xưởng.")
            if assets:
                from healthvideo.workflows.production_retry import production_incident

                # Escalations have their own key. Match the stored, un-rebased
                # production hold by fault before issuing its one retry.
                held = production_incident(root, ticket["slug"])
                if held and (held.revision, held.station, held.code, asdict(held.target)) == (
                    ticket["revision"], ticket["station"], ticket["code"], ticket["target"],
                ):
                    ticket["release_incident_key"] = held.key()
                fixed_by = _asset_ticket_fix(root, ticket, paths)
            else:
                fixed_by = commit
            fixed_at = _now().isoformat()
            ticket.update(status="fixed", fixed_by=f"env:{fixed_at}" if env else fixed_by, fixed_at=fixed_at)
            write_yaml_atomic(directory / f"{ticket_id}.yaml", {k: v for k, v in ticket.items() if k != "id"})
        elif ticket["status"] != "fixed" or not (
            (assets and fixed_by.startswith("assets:"))
            or (env and fixed_by.startswith("env:"))
            or (commit and fixed_by.lower() == commit)
        ):
            raise ValueError("Phiếu kỹ thuật đã đóng.")
        _record_ticket_release(root, ticket)
    clear_ticket_holds(
        root,
        ticket,
        status="fixed",
        reason=f"fixed_by:{ticket.get('fixed_by') or ''}",
        clear_block=False,
    )
    if assets:
        from healthvideo.workflows import repair_service

        revision = _ticket_asset_root(root, ticket)
        _ensure_visual_review_turn(
            revision,
            source=f"ticket {ticket_id}",
            issue_key=ticket["incident_key"],
            prefix=f"ticket-assets:{ticket_id}:{ticket['fixed_at']}",
        )
        repair_service.clear_visual_exhausted_state(
            root, str(ticket["slug"]), str(ticket["revision"]), ticket=ticket,
        )


def _ensure_visual_review_turn(revision: Path, *, source: str, issue_key: str, prefix: str) -> None:
    from healthvideo.workflows import review_budget

    if not review_budget.enabled(revision):
        return
    idx = 0
    while review_budget.review_budget_status(revision, "visual")["exhausted"]:
        idx += 1
        review_budget.grant_extra_round(
            revision, "visual", source=source, issue_key=issue_key, grant_id=f"{prefix}:{idx}",
        )
        if idx >= 16:
            break


def _scan_png_cache_by_sha(cache_dir: Path, wanted: set[str]) -> dict[str, Path]:
    found: dict[str, Path] = {}
    if not wanted or not cache_dir.is_dir() or cache_dir.is_symlink():
        return found
    resolved_base = cache_dir.resolve()
    for dirpath, dirnames, filenames in os.walk(cache_dir):
        base = Path(dirpath)
        dirnames[:] = sorted(
            d for d in dirnames
            if not (base / d).is_symlink() and (base / d).resolve().is_relative_to(resolved_base)
        )
        for fname in sorted(filenames):
            candidate = base / fname
            if (candidate.suffix.lower() != ".png" or candidate.is_symlink()
                    or not candidate.is_file() or not candidate.resolve().is_relative_to(resolved_base)):
                continue
            digest = sha256_file(candidate)
            if digest in wanted and digest not in found:
                found[digest] = candidate
                if len(found) == len(wanted):
                    return found
    return found


def requeue_ticket_assets(root: Path, ticket_id: str) -> list[str]:
    """Requeue replacement PNGs for an already-closed asset ticket using recorded SHA evidence."""
    from healthvideo.workflows import (
        gate_review,
        production_retry,
        repair_service,
        visual_review,
    )

    directory = _ticket_directory(root)
    with _lock(directory / ".tickets-lock"):
        ticket = read_ticket(root, ticket_id)
        slug = str(ticket.get("slug") or "")
        _logs(root, slug)
        paths = ticket_asset_paths(ticket)
        fixed_by = str(ticket.get("fixed_by") or "")
        if ticket["status"] != "fixed" or not paths or not fixed_by.startswith("assets:"):
            raise ValueError("Chỉ nạp lại hình cho phiếu dựng hình đã đóng bằng --assets.")
        fixed_list = [s.strip() for s in fixed_by.removeprefix("assets:").split(",") if s.strip()]
        evidence_map = ticket.get("asset_fix_evidence") or {}
        expected_shas: dict[str, str] = {}
        for idx, name in enumerate(paths):
            ev = evidence_map.get(name) if isinstance(evidence_map, dict) else None
            sha = (
                (ev.get("png") if isinstance(ev, dict) else None)
                or (fixed_list[idx] if len(fixed_list) == len(paths) else None)
            )
            if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
                raise ValueError(f"Phiếu thiếu SHA-256 hợp lệ cho hình thay thế: {name}")
            expected_shas[name] = sha

        revision = _ticket_asset_root(root, ticket)
        med_paths = {p.resolve() for p in gate_review.medical_reviewed_paths(revision).values()}
        for name in paths:
            if visual_review._safe_path(revision, name).resolve() in med_paths:
                raise ValueError(f"Không ghi đè file thuộc cổng y khoa: {name}")

        sources: dict[str, Path] = {}
        internal_by_sha: dict[str, Path] | None = None
        for name, sha in expected_shas.items():
            official = visual_review._win_io_path(visual_review._safe_path(revision, name))
            if official.is_file() and not official.is_symlink() and sha256_file(official) == sha:
                sources[name] = official
                continue
            backup = visual_review._win_io_path(visual_review._ticket_replacement_backup_path(revision, sha))
            if backup.is_file() and not backup.is_symlink() and sha256_file(backup) == sha:
                sources[name] = backup
                continue
            if internal_by_sha is None:
                internal_by_sha = {
                    sha256_file(visual_review._win_io_path(p)): visual_review._win_io_path(p)
                    for p in visual_review._internal_png_candidates(revision)
                }
            if sha in internal_by_sha:
                sources[name] = internal_by_sha[sha]

        for cache_name in ("flux-retry", "flux", "nano-banana"):
            remaining_shas = {sha for name, sha in expected_shas.items() if name not in sources}
            if not remaining_shas:
                break
            hits = _scan_png_cache_by_sha(root / "cache" / cache_name, remaining_shas)
            sources.update({name: hits[sha] for name, sha in expected_shas.items() if name not in sources and sha in hits})

        missing = [f"{name} ({sha[:12]})" for name, sha in expected_shas.items() if name not in sources]
        if missing:
            raise ValueError("Không tìm thấy file PNG khớp SHA của phiếu: " + ", ".join(missing))

        for name, sha in expected_shas.items():
            src = sources[name]
            visual_review.store_ticket_replacement_png(revision, src, sha)
            official = visual_review._safe_path(revision, name)
            if not official.is_file() or sha256_file(official) != sha:
                visual_review._copy_file_atomic(src, official)
        visual_review.queue_ticket_replacements(revision, expected_shas, force=True)

        requeue_at = _now().isoformat()
        _ensure_visual_review_turn(
            revision,
            source=f"ticket-requeue {ticket_id}",
            issue_key=ticket["incident_key"],
            prefix=f"ticket-requeue:{ticket_id}:{requeue_at}",
        )
        release_keys = {ticket.get("release_incident_key") or ticket["incident_key"]}
        held = production_retry.production_incident(root, slug)
        if held and held.revision == ticket["revision"] and held.station == "produce":
            release_keys.add(held.key())
        source = f"{ticket_id}:requeue:{requeue_at}"
        with _journal(root, slug) as entries:
            for key in release_keys:
                entry = entries.setdefault(key, {
                    "key": key, "incident": None, "attempts": [], "releases": [], "decision": None,
                })
                if held and key == held.key() and key != (ticket.get("release_incident_key") or ticket["incident_key"]):
                    if entry.get("incident") is None:
                        entry["incident"] = asdict(held)
                else:
                    _populate_ticket_incident(entry, ticket)
                entry["releases"].append({
                    "at": requeue_at, "why": "ticket_fixed", "source": source, "commit": fixed_by,
                })

    repair_service.clear_visual_exhausted_state(
        root, slug, str(ticket["revision"]), ticket=ticket,
        supersede_reason=f"Đã nạp lại hình thay thế từ phiếu {ticket_id}.",
    )
    return paths
