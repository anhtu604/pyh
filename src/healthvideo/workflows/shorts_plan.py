"""Vertical 9:16 Shorts / Reels / TikTok planning step (`shorts_plan`)."""

from __future__ import annotations

import re
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from healthvideo.domain.clip_plan import (
    CTA_FRAMES,
    FPS,
    MAX_CLIP_FRAMES,
    ClipPlan,
    ClipSpec,
    build_series_plan,
    resolve_clip_scenes,
    resolve_series_scenes,
    validate_clip_plan,
)
from healthvideo.domain.evidence import EvidenceClaim
from healthvideo.domain.explainer import Nonblank
from healthvideo.domain.hook_outro import narration_matches_script
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.queue import SERIES_DISTRIBUTION, TIKTOK_FULL_DISTRIBUTION
from healthvideo.domain.script import Script
from healthvideo.domain.storyboard import Storyboard
from healthvideo.storage.files import (
    canonical_json_hash,
    read_agent_yaml,
    read_yaml,
    write_yaml_atomic,
)
from healthvideo.storage.revision_lock import revision_lock
from healthvideo.workflows.create_project_v2 import project_distribution
from healthvideo.workflows.draft import _project
from healthvideo.workflows.incidents import IncidentError, ValidationIncidentError

SHORTS_PLAN_ARTIFACT = "posts/shorts-plan.yaml"
SERIES_PLAN_ARTIFACT = "posts/series-plan.yaml"
_CLAIM_REF_RE = re.compile(r"\[claim:([^\]]+)\]")
STYLE_A_MASCOT_MAX_WIDTH_PERCENT = 28.0
STYLE_A_SUBTITLE_POSITION = "bottom_center"
STYLE_A_HOOK_MAX_SECONDS = 2.0

_REVISION_LOCK_STATE = threading.local()
_REVISION_THREAD_GUARDS_LOCK = threading.Lock()
_REVISION_THREAD_GUARDS: dict[Path, threading.RLock] = {}


def _revision_thread_guard(resolved: Path) -> threading.RLock:
    with _REVISION_THREAD_GUARDS_LOCK:
        guard = _REVISION_THREAD_GUARDS.get(resolved)
        if guard is None:
            guard = threading.RLock()
            _REVISION_THREAD_GUARDS[resolved] = guard
        return guard


@contextmanager
def revision_tx_lock(revision: Path, *, timeout: float = 60) -> Iterator[None]:
    """Thread-reentrant wrapper around OS ``revision_lock`` for read/write sync."""
    resolved = revision.resolve()
    held: set[Path] | None = getattr(_REVISION_LOCK_STATE, "held", None)
    if held is None:
        held = set()
        _REVISION_LOCK_STATE.held = held
    if resolved in held:
        yield
        return
    guard = _revision_thread_guard(resolved)
    with guard, revision_lock(resolved, timeout=timeout):
        held.add(resolved)
        try:
            yield
        finally:
            held.discard(resolved)


class ShortClipSpec(BaseModel):
    """Validated vertical clip specification keeping medical caveats and 9:16 Style A safe zones."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^CL\d{2}$")
    title: str = Field(min_length=1, max_length=120)
    hook_text: Nonblank
    start_scene_id: Nonblank
    end_scene_id: Nonblank
    hook_scene_id: Nonblank | None = None
    outro_scene_id: Nonblank | None = None
    target_seconds: int = Field(gt=0, le=MAX_CLIP_FRAMES // FPS)
    loop_bridge: str = ""
    caption: Nonblank
    safety_caveat: Nonblank
    safe_zone_checked: bool = False
    mascot_max_width_percent: float = Field(
        default=STYLE_A_MASCOT_MAX_WIDTH_PERCENT,
        gt=0,
        le=STYLE_A_MASCOT_MAX_WIDTH_PERCENT,
        allow_inf_nan=False,
    )
    subtitle_position: Literal["bottom_center"] = STYLE_A_SUBTITLE_POSITION
    hook_window_seconds: float = Field(
        default=STYLE_A_HOOK_MAX_SECONDS,
        gt=0,
        le=STYLE_A_HOOK_MAX_SECONDS,
        allow_inf_nan=False,
    )

    @model_validator(mode="after")
    def _require_safe_zone(self) -> ShortClipSpec:
        if not self.safe_zone_checked:
            raise ValueError(f"{self.id}: 9:16 safe zone must be verified (safe_zone_checked=true)")
        return self


class ShortsPlan(BaseModel):
    """Collection of 1-4 vertical short plans derived from medically approved content."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["1.0"] = "1.0"
    revision_hash: str = ""
    clips: tuple[ShortClipSpec, ...] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def _unique_ids(self) -> ShortsPlan:
        ids = [clip.id for clip in self.clips]
        if len(ids) != len(set(ids)):
            raise ValueError("shorts plan clip IDs must be unique")
        return self


def resolve_revision_root(revision_or_project: Path) -> Path:
    """Accept either a revision directory or a project directory and return its revision path."""
    if (revision_or_project / "project.yaml").is_file() and not (
        revision_or_project / "script/script.yaml"
    ).is_file():
        project = _project(revision_or_project)
        return revision_or_project / "revisions" / project.active_revision
    return revision_or_project


def _revision_hash(revision: Path) -> str:
    script_path = revision / "script/script.yaml"
    sb_path = revision / "storyboard/storyboard.yaml"
    if not script_path.is_file() or not sb_path.is_file():
        raise ValueError("shorts_plan requires script/script.yaml and storyboard/storyboard.yaml")
    return canonical_json_hash(
        {"script": read_yaml(script_path), "storyboard": read_yaml(sb_path)}
    )


def _verify_medical_gate(revision: Path, *, require_medical_approval: bool) -> None:
    if not require_medical_approval:
        return
    from healthvideo.domain.gate_review import GateKind
    from healthvideo.workflows.gate_review import require_current_approval

    require_current_approval(
        revision,
        GateKind.MEDICAL,
        missing_error="Mapping shorts_plan requires a current medical approval",
        kind_error="Mapping shorts_plan requires a medical approval record",
        stale_error="Mapping shorts_plan requires a current medical approval",
        missing_exc=ValueError,
    )


def _load_ledger_claims(revision: Path) -> dict[str, EvidenceClaim]:
    ledger_path = revision / "evidence/ledger.yaml"
    if not ledger_path.is_file():
        raise FileNotFoundError(f"shorts_plan requires {ledger_path}")
    ledger = read_yaml(ledger_path)
    return {
        claim.id: claim
        for claim in (
            EvidenceClaim.model_validate(item) for item in ledger.get("claims", [])
        )
    }


def plan_series_for_timing(revision: Path, storyboard: Storyboard) -> ClipPlan:
    """Dựng bộ phần theo storyboard đã mang timing ước lượng hoặc timing TTS."""
    return build_series_plan(storyboard, _load_ledger_claims(revision))


def save_estimated_series_plan(project_dir: Path) -> Path:
    """Ghi kế hoạch để xem trước cổng y khoa, với cùng bộ tính thời lượng P1."""
    from healthvideo.render.timing import (
        calibrated_rate,
        estimate_line_ms,
        retime_storyboard,
    )
    from healthvideo.workflows.voice_preview import draft_line_ms

    if project_distribution(project_dir) != SERIES_DISTRIBUTION:
        raise ValueError("Chỉ dự án youtube_tiktok_series mới có kế hoạch bộ phần")
    project = _project(project_dir)
    revision = project_dir / "revisions" / project.active_revision
    with revision_tx_lock(revision):
        pre_gate = project.state in {WorkflowState.DRAFT_READY, WorkflowState.AWAITING_MEDICAL_REVIEW}
        _verify_medical_gate(revision, require_medical_approval=not pre_gate)
        script = Script.model_validate(read_yaml(revision / "script/script.yaml"))
        board = Storyboard.model_validate(read_yaml(revision / "storyboard/storyboard.yaml"))
        measured = None
        if board.quality_profile == "r5_v1" and calibrated_rate(project_dir, script.language) is None:
            measured = draft_line_ms(project_dir, script)
        timing = measured if measured is not None else estimate_line_ms(script, project_dir)
        timed, _ = retime_storyboard(board, timing)
        plan = plan_series_for_timing(revision, timed)
        target = revision / SERIES_PLAN_ARTIFACT
        write_yaml_atomic(target, {
            "revision_hash": _revision_hash(revision),
            "plan": plan.model_dump(mode="json"),
            "duration_frames": {
                key: sum(scene.duration_frames for scene in scenes) + CTA_FRAMES
                for key, scenes in resolve_series_scenes(plan, timed).items()
            },
        })
        return target


def load_estimated_series_plan(revision: Path) -> ClipPlan:
    """Đọc kế hoạch dự kiến cho đúng bản kịch bản và storyboard hiện hành."""
    try:
        data = read_yaml(revision / SERIES_PLAN_ARTIFACT)
    except yaml.YAMLError as error:
        raise ValueError("Kế hoạch bộ phần không đọc được") from error
    if data.get("revision_hash") != _revision_hash(revision):
        raise ValueError("Kế hoạch bộ phần đã cũ so với kịch bản hoặc storyboard")
    plan = ClipPlan.model_validate(data.get("plan"))
    board = Storyboard.model_validate(read_yaml(revision / "storyboard/storyboard.yaml"))
    resolve_series_scenes(plan, board)
    return plan


def _validate_locked_clip_ranges(revision: Path, plan: ClipPlan) -> None:
    from healthvideo.workflows.gate_review import MEDICAL_APPROVAL_ARTIFACT
    from healthvideo.workflows.long_form import CLIP_PLAN_ARTIFACT

    if not (revision / MEDICAL_APPROVAL_ARTIFACT).is_file():
        return
    _verify_medical_gate(revision, require_medical_approval=True)
    approved = ClipPlan.model_validate(read_yaml(revision / CLIP_PLAN_ARTIFACT))
    fields = {"first_scene_id", "last_scene_id", "hook_scene_id", "outro_scene_id"}
    approved_ranges = {clip.id: clip.model_dump(include=fields) for clip in approved.clips}
    for clip in plan.clips:
        if approved_ranges.get(clip.id) != clip.model_dump(include=fields):
            raise ValueError(f"{clip.id}: scene range, hook and outro must match the locked clip-plan")


def _validate_and_map_shorts_plan(
    plan: ShortsPlan,
    script: Script,
    storyboard: Storyboard,
    claims: Mapping[str, EvidenceClaim],
    *,
    require_long_form_bounds: bool,
) -> ClipPlan:
    scene_index = {scene.id: idx for idx, scene in enumerate(storyboard.scenes)}
    line_by_id = {line.id: line for line in script.lines}
    mapped_clips: list[ClipSpec] = []

    for clip in plan.clips:
        if clip.start_scene_id not in scene_index:
            raise ValueError(f"{clip.id}: unknown start_scene_id {clip.start_scene_id}")
        if clip.end_scene_id not in scene_index:
            raise ValueError(f"{clip.id}: unknown end_scene_id {clip.end_scene_id}")
        start_idx = scene_index[clip.start_scene_id]
        end_idx = scene_index[clip.end_scene_id]
        if start_idx > end_idx:
            raise ValueError(f"{clip.id}: start_scene_id must not come after end_scene_id")

        for text_field in (clip.hook_text, clip.caption, clip.safety_caveat):
            for cid in _CLAIM_REF_RE.findall(text_field):
                if cid not in claims:
                    raise ValueError(f"{clip.id}: unknown ledger claim {cid}")

        dedicated: dict[str, str | None] = {}
        for purpose, explicit in (
            ("clip_hook", clip.hook_scene_id), ("clip_outro", clip.outro_scene_id),
        ):
            candidates = [
                scene.id for scene in storyboard.scenes
                if scene.clip_only == clip.id
                and (line := line_by_id.get(scene.script_line_id)) is not None
                and line.clip_id == clip.id and line.purpose == purpose
            ]
            if explicit is None and len(candidates) > 1:
                raise ValueError(f"{clip.id}: ambiguous {purpose} scenes; select a scene ID")
            dedicated[purpose] = explicit or (candidates[0] if candidates else None)

        mapped = ClipSpec(
            id=clip.id,
            title=clip.title.strip()[:100],
            first_scene_id=clip.start_scene_id,
            last_scene_id=clip.end_scene_id,
            hook_scene_id=dedicated["clip_hook"],
            outro_scene_id=dedicated["clip_outro"],
            mascot_max_width_percent=clip.mascot_max_width_percent,
            subtitle_position=clip.subtitle_position,
            hook_window_seconds=clip.hook_window_seconds,
        )
        for scene in resolve_clip_scenes(mapped, storyboard):
            if scene.script_line_id is not None:
                line = line_by_id.get(scene.script_line_id)
                if line is None or not narration_matches_script(scene.narration, line.text):
                    raise ValueError(
                        f"{clip.id}: scene {scene.id} narration diverges from approved script"
                    )

        mapped_clips.append(mapped)

    clip_plan = ClipPlan(clips=tuple(mapped_clips))
    if require_long_form_bounds:
        try:
            validate_clip_plan(clip_plan, storyboard, claims, script=script, require_style_a=True)
        except IncidentError as error:
            incident = error.incident
            raise ValidationIncidentError(
                replace(
                    incident, station="shorts_plan",
                    target=replace(incident.target, file=SHORTS_PLAN_ARTIFACT),
                )
            ) from error
    return clip_plan


def sync_shorts_plan_to_clip_plan(
    revision_root: Path,
    *,
    require_medical_approval: bool = True,
) -> ClipPlan:
    """Validate ``posts/shorts-plan.yaml`` against medically approved artifacts and map to ``ClipPlan``."""
    revision = resolve_revision_root(revision_root)
    with revision_tx_lock(revision):
        shorts_path = revision / SHORTS_PLAN_ARTIFACT
        if not shorts_path.is_file():
            raise FileNotFoundError(f"Missing shorts plan: {shorts_path}")

        _verify_medical_gate(revision, require_medical_approval=require_medical_approval)

        script_path = revision / "script/script.yaml"
        sb_path = revision / "storyboard/storyboard.yaml"
        ledger_path = revision / "evidence/ledger.yaml"
        for required in (script_path, sb_path, ledger_path):
            if not required.is_file():
                raise FileNotFoundError(f"shorts_plan sync requires {required}")

        script = Script.model_validate(read_yaml(script_path))
        storyboard = Storyboard.model_validate(read_yaml(sb_path))
        if storyboard.format_profile != "youtube_long":
            raise ValueError("sync_shorts_plan_to_clip_plan requires a youtube_long storyboard")

        claims = _load_ledger_claims(revision)
        plan = ShortsPlan.model_validate(read_yaml(shorts_path))
        expected_rev_hash = _revision_hash(revision)
        if not plan.revision_hash or plan.revision_hash != expected_rev_hash:
            raise ValueError(
                "posts/shorts-plan.yaml revision_hash does not match approved script/storyboard"
            )

        # Existing outputs may use cuts saved before the locked-range rule.
        return _validate_and_map_shorts_plan(
            plan, script, storyboard, claims, require_long_form_bounds=True
        )


def load_effective_clip_specs(
    revision_root: Path,
    *,
    require_medical_approval: bool = True,
) -> ClipPlan:
    """Delegate to ``long_form.load_effective_clip_specs`` without top-level circular imports."""
    from healthvideo.workflows.long_form import load_effective_clip_specs as _load

    return _load(revision_root, require_medical_approval=require_medical_approval)


def save_shorts_plan(project_dir: Path, file_path: Path) -> Path:
    """Validate a shorts plan against storyboard, ledger and clip-plan rules, then save atomically."""
    dist = project_distribution(project_dir)
    if dist == SERIES_DISTRIBUTION:
        raise ValueError("Kế hoạch bộ phần do xưởng tính trực tiếp từ storyboard")
    if dist == TIKTOK_FULL_DISTRIBUTION:
        raise ValueError("Dự án TikTok dọc trọn bộ (tiktok_full) không dùng kế hoạch clip cắt (shorts-plan)")
    project = _project(project_dir)
    revision = project_dir / "revisions" / project.active_revision
    with revision_tx_lock(revision):
        rev_hash = _revision_hash(revision)
        script = Script.model_validate(read_yaml(revision / "script/script.yaml"))
        storyboard = Storyboard.model_validate(read_yaml(revision / "storyboard/storyboard.yaml"))
        claims = _load_ledger_claims(revision)
        plan = ShortsPlan.model_validate(read_agent_yaml(file_path))
        mapped = _validate_and_map_shorts_plan(
            plan,
            script,
            storyboard,
            claims,
            require_long_form_bounds=(storyboard.format_profile == "youtube_long"),
        )
        if storyboard.format_profile == "youtube_long":
            _validate_locked_clip_ranges(revision, mapped)
        stamped = plan.model_copy(update={"revision_hash": rev_hash})
        target = revision / SHORTS_PLAN_ARTIFACT
        target.parent.mkdir(parents=True, exist_ok=True)
        write_yaml_atomic(target, stamped.model_dump(mode="json"))
        return target


def missing_dependencies(project_dir: Path) -> tuple[str, ...]:
    """Return missing or stale prerequisites before running `shorts_plan` (Q4)."""
    if not (project_dir / "project.yaml").is_file():
        return ("project.yaml",)
    try:
        revision = resolve_revision_root(project_dir)
    except (OSError, ValueError):
        return ("project.yaml",)
    missing: list[str] = []
    for rel in ("script/script.yaml", "storyboard/storyboard.yaml", "evidence/ledger.yaml"):
        if not (revision / rel).is_file():
            missing.append(rel)
    try:
        _verify_medical_gate(revision, require_medical_approval=True)
    except (OSError, TypeError, ValueError):
        missing.append("reviews/medical-approval.yaml")
    return tuple(missing)


def shorts_plan_ready(project_dir: Path) -> bool:
    """Return True when active revision has a valid ``posts/shorts-plan.yaml`` for current revision."""
    if not (project_dir / "project.yaml").is_file():
        return False
    try:
        project = _project(project_dir)
        revision = project_dir / "revisions" / project.active_revision
        with revision_tx_lock(revision):
            dist = project_distribution(project_dir)
            if dist == TIKTOK_FULL_DISTRIBUTION:
                return True
            if dist == SERIES_DISTRIBUTION:
                pre_gate = project.state in {WorkflowState.DRAFT_READY, WorkflowState.AWAITING_MEDICAL_REVIEW}
                _verify_medical_gate(revision, require_medical_approval=not pre_gate)
                load_estimated_series_plan(revision)
                return True
            target = revision / SHORTS_PLAN_ARTIFACT
            if not target.is_file():
                return False
            sync_shorts_plan_to_clip_plan(revision)
    except (OSError, TypeError, ValueError):
        return False
    return True
