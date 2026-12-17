"""Select the next factory workflow step for a project state and run the queue."""

import inspect
import json
import os
import re
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

import yaml

from healthvideo.agents import (
    ACTIVITY_FILE,
    BUSY_REST,
    CODE_WRITER_ROLES,
    DEFAULT_REST,
    QUOTA_FILE,
    SHARED_CODE_PREFIXES,
    AgentResult,
    AllAgentsExhausted,
    QuotaBook,
    invoke_with_failover,
)
from healthvideo.company import (
    CRITIC_OF,
    FIXER_ROLE,
    Company,
    ModelSlot,
    Role,
    fixer_skill_block,
    load_company,
    role_skill_block,
)
from healthvideo.domain.evidence import EvidenceClaim, SourceRecord
from healthvideo.domain.gate_review import GateApprovalRecord
from healthvideo.domain.hook_outro import CHANNEL_OUTRO_TEXT, OUTRO_TEXT
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.queue import (
    SERIES_DISTRIBUTION,
    TIKTOK_FULL_DISTRIBUTION,
    QueueEntry,
)
from healthvideo.domain.script import Script
from healthvideo.domain.script_style import lint_script_style
from healthvideo.process import process_token
from healthvideo.project_codes import (
    is_myth_rebuttal_project,
    is_myth_rebuttal_series,
)
from healthvideo.qa.script import review_script
from healthvideo.storage.explainer import read_explainer
from healthvideo.storage.files import (
    AGENT_UTF8_RULE,
    AgentEncodingError,
    canonical_json_hash,
    read_agent_text,
    read_agent_yaml,
    read_yaml,
    sha256_file,
    write_text_atomic,
    write_yaml_atomic,
)
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.storage.queue import load_queue
from healthvideo.storage.revision_lock import revision_lock
from healthvideo.workflows import (
    app_update,
    auto_resolution,
    change_request,
    chat,
    decision,
    doctor_questions,
    expert,
    holds,
    incidents,
    product_review,
    production_retry,
    review_budget,
    rework,
    scoped_review,
    script_review,
    visual_review,
)
from healthvideo.workflows.adopt_r5 import r5_active
from healthvideo.workflows.create_project_v2 import project_distribution
from healthvideo.workflows.factory_standards import style_a_active
from healthvideo.workflows.gate_review import (
    MEDICAL_APPROVAL_ARTIFACT,
    POSTS_ARTIFACT,
    check_revision_posts,
    sync_revision_post_chapters,
)
from healthvideo.workflows.guidance import (
    BRIEF_MAX_BYTES,
    FEEDBACK_MAX_BYTES,
    truncate_utf8,
)
from healthvideo.workflows.production_retry import (
    _sanitize_reason,
    agent_retry_status,
    clear_agent_retry,
    clear_model_resume,
    clear_retry,
    record_agent_failure,
    record_failure,
    record_model_resume,
    retry_deadlines,
    retry_status,
)
from healthvideo.workflows.script_review import (
    in_rewrite_loop,
    next_script_action,
    previous_review_notes,
    record_review,
    reset_for_doctor_guidance,
    revision_notes,
    script_hash,
)
from healthvideo.workflows.shorts_plan import (
    SERIES_PLAN_ARTIFACT,
    SHORTS_PLAN_ARTIFACT,
    ShortsPlan,
    load_estimated_series_plan,
    save_estimated_series_plan,
    shorts_plan_ready,
)
from healthvideo.workflows.standards import prompt_block
from healthvideo.workflows.storyboard_design import (
    anatomy3d_prompt_context,
    storyboard_failure,
    storyboard_validation_error,
)
from healthvideo.workflows.visual_review import prepare_stale_review, review_pending
from healthvideo.workflows.voice_prep import (
    VOICE_PREP_ARTIFACT,
    VoicePrepSheet,
    try_auto_voice_prep,
)
from healthvideo.workflows.voice_prep import (
    voice_prep_ready as default_voice_prep_ready,
)

model_resume_step = production_retry.model_resume_step

StepKind = Literal[
    "create",
    "research",
    "draft",
    "storyboard_design",
    "voice_prep",
    "script_review",
    "submit_medical",
    "posts",
    "shorts_plan",
    "produce",
    "visual_review",
    "product_review",
    "revise_product",
    "submit_video",
    "revise_medical",
    "revise_production",
]
AgentOutcome = Literal[
    "submitted",
    "waiting_dependency",
    "returned_out_of_scope",
    "blocked_with_reason",
    "submission_rejected",
]
AGENT_STEPS: frozenset[str] = frozenset(
    {
        "research",
        "draft",
        "storyboard_design",
        "voice_prep",
        "script_review",
        "posts",
        "shorts_plan",
        "visual_review",
        "product_review",
        "revise_product",
        "revise_medical",
        "revise_production",
    }
)

_STEP_BY_STATE: dict[WorkflowState, StepKind] = {
    WorkflowState.TOPIC_SELECTED: "research",
    WorkflowState.RESEARCH_IN_PROGRESS: "research",
    WorkflowState.EVIDENCE_READY: "draft",
    WorkflowState.DRAFT_READY: "script_review",
    WorkflowState.MEDICALLY_APPROVED: "produce",
    WorkflowState.PRODUCTION_IN_PROGRESS: "produce",
    WorkflowState.NEEDS_MEDICAL_REVISION: "revise_medical",
    WorkflowState.NEEDS_PRODUCTION_REVISION: "revise_production",
}

_GUIDANCE_STEPS_BY_STATE: dict[WorkflowState, frozenset[str]] = {
    WorkflowState.TOPIC_SELECTED: frozenset({"research"}),
    WorkflowState.RESEARCH_IN_PROGRESS: frozenset({"research"}),
    WorkflowState.EVIDENCE_READY: frozenset({"draft", "research"}),
    WorkflowState.DRAFT_READY: frozenset({"draft", "script_review", "storyboard_design", "voice_prep", "research"}),
    WorkflowState.NEEDS_MEDICAL_REVISION: frozenset({"revise_medical", "research"}),
    WorkflowState.MEDICALLY_APPROVED: frozenset({"shorts_plan", "posts", "visual_review", "revise_product"}),
    WorkflowState.PRODUCTION_IN_PROGRESS: frozenset({
        "shorts_plan", "posts", "visual_review", "revise_product", "product_review",
    }),
    WorkflowState.NEEDS_PRODUCTION_REVISION: frozenset({"revise_production", "shorts_plan"}),
}


_SHARED_CODE_PREFIXES = ("src/", "video/src/", "tests/", "tools/", "profiles/")


def _is_shared_code_path(path: Path, repo: Path) -> bool:
    try:
        rel = path.resolve().relative_to(repo.resolve()).as_posix()
    except ValueError:
        return False
    return rel.startswith(_SHARED_CODE_PREFIXES)


def guidance_step_allowed(state: WorkflowState, step: str) -> bool:
    return step in _GUIDANCE_STEPS_BY_STATE.get(state, ())


def _leader_guidance_path(root: Path, slug: str) -> Path:
    return root / "topics" / "logs" / slug / "leader-guidance.yaml"


def _active_leader_guidance(root: Path, project_dir: Path) -> dict[str, Any] | None:
    from healthvideo.workflows import guidance

    path = _leader_guidance_path(root, project_dir.name)
    if not path.is_file():
        return None
    try:
        active_revision = resolve_project_layout(project_dir).manifest.active_revision
    except (OSError, ValueError, TypeError, yaml.YAMLError):
        return None
    return guidance.read(path, project_dir, active_revision, prune_other_revision=True)


def _change_touches_script(project_dir: Path, note: str) -> bool:
    """Return False only when the change request targets non-script IDs exclusively."""
    try:
        plan = rework.prepare(project_dir, note, persist=False)
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return True
    scope = plan.get("scope") if isinstance(plan, Mapping) else None
    if not isinstance(scope, Mapping):
        return True
    return not (any(scope.values()) and not scope.get("script/script.yaml"))


_SCRIPT_LINE_ID_RE = re.compile(r"(?<![\w])L\d+(?![\w])")


def _request_mentions_script_lines(project_dir: Path, note: str) -> bool:
    """Return True when the request explicitly targets script lines, a prepend, or the whole script."""
    if _SCRIPT_LINE_ID_RE.search(note) or change_request.whole_script_requested(project_dir, note):
        return True
    try:
        artifact_root = resolve_project_layout(project_dir).artifact_root
        script_file = artifact_root / "script/script.yaml"
        if not script_file.is_file():
            return False
        script_raw = script_file.read_bytes().decode("utf-8")
        if rework.detect_prepend_request(note, {"script/script.yaml": script_raw}) is not None:
            return True
        data = read_yaml(script_file)
        lines = data.get("lines", []) if isinstance(data, dict) else []
        for item in lines:
            if not isinstance(item, dict):
                continue
            line_id = str(item.get("id") or "").strip()
            if line_id and re.search(r"(?<![\w])" + re.escape(line_id) + r"(?![\w])", note):
                return True
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return False
    return False


def _authorized_medical_prepend_paths(
    repair_root: Path,
    checkpoint: Mapping[Path, bytes],
) -> set[Path]:
    """Return paths legitimately written/removed by an authorized `step prepend-line` during revise_medical."""
    from healthvideo.workflows import script_review as script_review_mod
    from healthvideo.workflows import storyboard_parts

    plan_path = repair_root / rework.PLAN
    before_plan_bytes = checkpoint.get(plan_path)
    if before_plan_bytes is None or not plan_path.is_file():
        return set()
    if plan_path.read_bytes() == before_plan_bytes:
        return set()
    try:
        before_plan = yaml.safe_load(before_plan_bytes)
        after_plan = read_yaml(plan_path)
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return set()
    if not isinstance(before_plan, Mapping) or not isinstance(after_plan, Mapping):
        return set()
    if not before_plan.get("prepend"):
        return set()
    if (
        after_plan.get("request") != before_plan.get("request")
        or after_plan.get("snapshot") != before_plan.get("snapshot")
        or after_plan.get("note") != before_plan.get("note")
    ):
        return set()
    before_edits = list(before_plan.get("prepend_edits") or [])
    after_edits = list(after_plan.get("prepend_edits") or [])
    if len(after_edits) <= len(before_edits) or after_edits[: len(before_edits)] != before_edits:
        return set()
    added_lines, added_scenes, scene_shift = rework.effective_prepend_declaration(after_plan)
    if not added_lines or not scene_shift:
        return set()

    # Verify every pre-existing shifted part kept its scene content intact outside id/hashes.
    ignored_part_keys = {"id", "script_sha256", "input_hash", "contract_version"}
    parts_dir = repair_root / "storyboard/parts"
    for old_id, new_id in scene_shift.items():
        old_path = parts_dir / f"{old_id}.yaml"
        if old_path not in checkpoint:
            continue
        new_path = parts_dir / f"{new_id}.yaml"
        if not new_path.is_file():
            return set()
        try:
            old_part = yaml.safe_load(checkpoint[old_path])
            new_part = read_yaml(new_path)
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            return set()
        if not isinstance(old_part, Mapping) or not isinstance(new_part, Mapping):
            return set()
        if new_part.get("id") != new_id:
            return set()
        old_stripped = {k: v for k, v in old_part.items() if k not in ignored_part_keys}
        new_stripped = {k: v for k, v in new_part.items() if k not in ignored_part_keys}
        if old_stripped != new_stripped:
            return set()

    allowed: set[Path] = {
        plan_path,
        repair_root / "storyboard/parts-validation.yaml",
        repair_root / rework.STORYBOARD_PLAN,
        repair_root / storyboard_parts.METADATA,
    }
    for sid in (*added_scenes, *scene_shift.values()):
        allowed.add(parts_dir / f"{sid}.yaml")

    log_path = repair_root / script_review_mod.LOG
    if log_path in checkpoint and log_path.is_file() and log_path.read_bytes() != checkpoint[log_path]:
        try:
            before_log = yaml.safe_load(checkpoint[log_path])
            after_log = read_yaml(log_path)
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            return set()
        if not isinstance(before_log, Mapping) or not isinstance(after_log, Mapping):
            return set()
        if {k: v for k, v in before_log.items() if k != "coordinator_edits"} != {
            k: v for k, v in after_log.items() if k != "coordinator_edits"
        }:
            return set()
        prior_ce = list(before_log.get("coordinator_edits") or [])
        after_ce = list(after_log.get("coordinator_edits") or [])
        if len(after_ce) <= len(prior_ce) or after_ce[: len(prior_ce)] != prior_ce:
            return set()
        allowed.add(log_path)
    return allowed


def _has_open_questions(project_dir: Path) -> bool:
    if not (project_dir / "project.yaml").is_file():
        return False
    try:
        return bool(expert.open_questions(project_dir))
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return False


def next_step(state: WorkflowState | None) -> StepKind | None:
    """Return the next factory step for the given workflow state, or None."""
    if state is None:
        return "create"
    return _STEP_BY_STATE.get(state)


PROMPTS_DIR: Path = Path(__file__).resolve().parent.parent / "prompts"
_CRITIC_STEPS = {"script_review", "visual_review", "product_review"}
_CRITIC_REVIEW_INSTRUCTIONS = (
    "Ngân sách lượt chấm do Python quản lý. Khi được gọi là đã được phép chấm. "
    "Luôn kiểm các đầu vào được giao và ghi báo cáo đầy đủ. "
    "Không đọc sổ ngân sách, không tự dừng vì số lượt, không tự tạo revision hay nộp cổng duyệt."
)
PAUSED_FILE: str = "paused.yaml"


def is_project_paused(root: Path, slug: str) -> bool:
    """Return True if automation for this project has been paused by the doctor."""
    return (root / "topics" / "logs" / slug / PAUSED_FILE).is_file()


def _ticket_released_by_config_change(
    root: Path,
    slug: str,
    ticket: Mapping[str, Any],
    *,
    project_dir: Path | None,
    brief_context: str | None,
) -> bool:
    if project_dir is None or brief_context is None:
        return False
    station = str(ticket.get("station") or "")
    ticket_hash = str(ticket.get("input_hash") or "")
    if station not in AGENT_STEPS or not ticket_hash:
        return False
    try:
        step_entry = production_retry.agent_records(root, slug).get(station)
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return False
    if not isinstance(step_entry, Mapping):
        return False
    if step_entry.get("kind") != "configuration" or step_entry.get("fingerprint") != ticket_hash:
        return False
    try:
        current_fp = agent_fingerprint(root, project_dir, station, brief_context)
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return False
    return current_fp != production_retry._effective_fingerprint(step_entry)


def _has_open_dev_ticket(
    root: Path,
    slug: str,
    revision: str = "",
    *,
    project_dir: Path | None = None,
    brief_context: str | None = None,
) -> bool:
    """Return True if an open dev ticket exists for this project and revision."""
    from healthvideo.workflows.repair_service import (
        _is_review_budget_ticket,
        obsolete_review_budget_ticket,
        ticket_superseded_evidence,
    )

    try:
        tickets = incidents.open_tickets(root)
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return False
    for ticket in tickets:
        if ticket.get("slug") != slug:
            continue
        ticket_rev = ticket.get("revision")
        if not ticket_rev or not revision or str(ticket_rev) == str(revision):
            if _is_review_budget_ticket(ticket):
                continue
            if project_dir is not None and obsolete_review_budget_ticket(ticket, project_dir):
                continue
            if _ticket_released_by_config_change(
                root,
                slug,
                ticket,
                project_dir=project_dir,
                brief_context=brief_context,
            ):
                continue
            if ticket_superseded_evidence(
                root,
                slug,
                ticket,
                project_dir=project_dir,
                brief_context=brief_context,
            ) is not None:
                continue
            return True
    return False

HARD_RULES: tuple[str, ...] = (
    AGENT_UTF8_RULE,
    "Không chép toàn văn hay đoạn dài từ nguồn vào project; trích dẫn ≤ 25 từ kèm locator.",
    "Không tự sinh SVG/PNG giả làm ảnh nguồn; diễn giải ledger dùng visual source_card, evidence_highlight chỉ dùng crop nguồn thật đã đăng ký giấy phép.",
    "Không bịa nguồn, DOI, PMID, số liệu, kết quả nghiên cứu hay trải nghiệm của bác sĩ; mọi khẳng định y khoa phải trỏ tới claim trong ledger.",
    "Không bao giờ chạy `healthvideo review approve` hay `healthvideo review set-pin`, không tạo hoặc sửa file approval; hai cổng duyệt chỉ do bác sĩ quyết.",
    "Không commit, không push, không đổi nhánh git.",
    "Chỉ sửa file trong thư mục project được giao; ngoại lệ duy nhất là thêm component SVG mới trong `video/src/anatomy/` kèm test.",
    "Không đăng bài hay tải gì lên mạng xã hội.",
    "Báo cáo cuối lượt ngắn gọn, chỉ gồm các tệp đã sửa, lệnh kiểm đã chạy và kết quả (không áp cho nội dung sản phẩm như lời đọc, kịch bản, bài đăng vốn cần giữ đầy đủ chất lượng).",
)

PROMPT_FIELDS: tuple[str, ...] = (
    "project",
    "slug",
    "title",
    "question",
    "doctor_note",
    "reject_note",
    "distribution",
    "pb_series",
)


def render_prompt(
    step: str, *, company: Company | None = None, role: Role | None = None,
    use_fixer: bool = False, **fields: str,
) -> str:
    """Render the fixed prompt template for an agent workflow step."""
    if step not in AGENT_STEPS:
        msg = f"Unknown agent step: {step!r}"
        raise ValueError(msg)
    unknown = set(fields) - set(PROMPT_FIELDS)
    if unknown:
        msg = f"Unknown prompt fields: {sorted(unknown)!r}"
        raise ValueError(msg)
    company = company or load_company()
    owner_role = role or company.scope_role_for_step(step)
    template = (
        "revise_product_storyboard" if step == "revise_product" and owner_role.id == "storyboard_director"
        else step
    )
    text = (PROMPTS_DIR / f"{template}.md").read_text(encoding="utf-8")
    if fields.get("distribution") not in {SERIES_DISTRIBUTION, TIKTOK_FULL_DISTRIBUTION}:
        # Only non-default distribution workflows need the distribution-specific paragraph.
        text = re.sub(r"(?m)^.*\{distribution\}.*\n\n?", "", text)
    if step in _CRITIC_STEPS:
        # The source templates still contain old budget policy. Keep the quality
        # instructions that share those paragraphs and send only Python-owned policy.
        text = re.sub(r"(?m)^(?:D4|Budget bền) .*?(Thiếu hình/mapping/quyền.*|Độc lập .*|$)", r"\1", text)
        text = f"{text.replace(' và D4', '').rstrip()}\n\n{_CRITIC_REVIEW_INSTRUCTIONS}\n"
    for name in PROMPT_FIELDS:
        value = fields.get(name)
        replacement = value if value is not None else "(không có)"
        text = text.replace(f"{{{name}}}", replacement)
    if step == "storyboard_design":
        text = f"{text.rstrip()}\n\n{anatomy3d_prompt_context()}\n"
    if step == "draft" and fields.get("distribution") == SERIES_DISTRIBUTION:
        text = (f"{text.rstrip()}\n\nDạng dự án là youtube_tiktok_series. Chỉ viết lời bản dài, "
                "không viết dòng clip_hook hoặc clip_outro. Xưởng tự chia phần.\n")
    elif step == "draft" and fields.get("distribution") == TIKTOK_FULL_DISTRIBUTION:
        text = (f"{text.rstrip()}\n\nDạng dự án là tiktok_full (TikTok dọc trọn bộ 1080×1920, 1–10 phút). "
                "Chỉ viết lời bản dài, không viết dòng clip_hook hoặc clip_outro.\n")
    if step in {"draft", "script_review", "revise_medical"}:
        for name in ("style_examples.vi.md", "ai_writing_signs.vi.md"):
            examples_path = PROMPTS_DIR / name
            if examples_path.is_file():
                examples = examples_path.read_text(encoding="utf-8").strip()
                text = f"{text.rstrip()}\n\n{examples}\n"
    if (use_fixer or step.startswith("revise_")) and FIXER_ROLE in company.roles:
        skills_block = fixer_skill_block(owner_role.id, company)
    else:
        skills_block = role_skill_block(owner_role.id, company)
    if skills_block:
        text = f"{text.rstrip()}\n\n{skills_block.rstrip()}\n"
    rules_block = "\n".join(f"- {rule}" for rule in HARD_RULES)
    return f"{text.rstrip()}\n\n## Quy tắc cứng\n{rules_block}\n"


@dataclass(frozen=True)
class RunDeps:
    """Injected dependencies for running the topic queue."""

    create_project: Callable[[Path, QueueEntry], Path]
    read_state: Callable[[Path], WorkflowState]
    reject_note: Callable[[Path], str | None]
    python_steps: Mapping[str, Callable[[Path], None]]
    changed_code_paths: Callable[[Path], list[Path]]
    invoke: Callable[..., AgentResult] = invoke_with_failover
    posts_ready: Callable[[Path], bool] = lambda _: True
    storyboard_ready: Callable[[Path], bool] = lambda _: True
    voice_prep_ready: Callable[[Path], bool] = lambda _: True
    shorts_plan_ready: Callable[[Path], bool] = lambda _: True
    parallel_branches: bool = False
    code_snapshot: Callable[[Path], dict[str, str]] | None = None
    visual_review_pending: Callable[[Path], bool] = review_pending
    product_review_pending: Callable[[Path], bool] = product_review.pending
    # Spec 5.8: the writer starts only after the medical expert's brief exists. Production
    # wires ``expert.expert_brief_ready`` (factory_deps), like ``posts_ready``.
    expert_brief_ready: Callable[[Path], bool] = lambda _: True
    # Role table: which (cli, model) chain runs each agent step.
    company: Company = field(default_factory=load_company)


_REPORT_LOCK = threading.RLock()
_GPU_THREAD_LOCK = threading.Lock()
_GPU_LOCK_STATE = threading.local()
_TOPIC_LOCKS_GUARD = threading.Lock()
_TOPIC_LOCKS: dict[str, threading.RLock] = {}


def _topic_lock(slug: str) -> threading.RLock:
    with _TOPIC_LOCKS_GUARD:
        lock = _TOPIC_LOCKS.get(slug)
        if lock is None:
            lock = threading.RLock()
            _TOPIC_LOCKS[slug] = lock
        return lock


@contextmanager
def gpu_mutex(root: Path, *, wait: bool = True) -> Iterator[bool]:
    """Serialize heavy RTX 3060 GPU/TTS/Remotion production across threads and processes."""
    lock_file = (root / "cache" / "gpu-mutex.lock").resolve()
    depths: dict[str, int] | None = getattr(_GPU_LOCK_STATE, "depths", None)
    if depths is None:
        depths = {}
        _GPU_LOCK_STATE.depths = depths
    lock_key = str(lock_file)
    depth = depths.get(lock_key, 0)
    if depth > 0:
        depths[lock_key] = depth + 1
        try:
            yield True
        finally:
            depths[lock_key] = depth
        return
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    if not _GPU_THREAD_LOCK.acquire(blocking=wait):
        yield False
        return
    try:
        with lock_file.open("a+b") as stream:
            if stream.tell() == 0:
                stream.write(b"\0")
                stream.flush()
            if os.name == "nt":
                import msvcrt

                while True:
                    stream.seek(0)
                    try:
                        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        if not wait:
                            yield False
                            return
                        time.sleep(0.1)
            else:
                import fcntl

                try:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
                except BlockingIOError:
                    yield False
                    return
            depths[lock_key] = 1
            try:
                yield True
            finally:
                depths.pop(lock_key, None)
                if os.name == "nt":
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
    finally:
        _GPU_THREAD_LOCK.release()


def _maker_slots_for_critic(
    root: Path,
    slug: str,
    critic_role: str,
    company: Company | None = None,
) -> tuple[ModelSlot, ...]:
    maker_order = CRITIC_OF.get(critic_role,
                               ('storyboard_director',) if critic_role == 'art_director' else ())
    maker_roles = set(maker_order)
    if not maker_roles:
        return ()
    act_path = root / ACTIVITY_FILE
    if not act_path.is_file():
        return ()
    try:
        lines = act_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ()
    overall_latest: dict[str, ModelSlot] = {}
    since_last_critic: dict[str, ModelSlot] = {}
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("slug") != slug or row.get("ok") is not True:
            continue
        role = row.get("role")
        if role == critic_role:
            since_last_critic.clear()
            continue
        scoped_storyboard_maker = (
            critic_role == "product_critic" and role == "storyboard_director" and row.get("step") == "revise_product"
        )
        fixer_maker_steps = {
            "script_critic": frozenset({"draft", "revise_medical", "storyboard_design"}),
            "art_director": frozenset({"storyboard_design"}),
            "product_critic": frozenset({"revise_product", "revise_production"}),
        }.get(critic_role, frozenset())
        fixer_maker = role == FIXER_ROLE and row.get("step") in fixer_maker_steps
        if (role in maker_roles or scoped_storyboard_maker or fixer_maker) and row.get("cli") and row.get("model"):
            try:
                slot = ModelSlot(cli=str(row["cli"]), model=str(row["model"]))
            except ValueError:
                continue
            overall_latest[str(role)] = slot
            since_last_critic[str(role)] = slot
    latest_by_role = since_last_critic or overall_latest
    if not latest_by_role:
        return ()
    excluded = tuple(dict.fromkeys(latest_by_role.values()))
    return excluded


def _invoke_supports_exclude(invoke_fn: object) -> bool:
    try:
        sig = inspect.signature(invoke_fn)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    return "exclude_slots" in sig.parameters or any(
        param.kind == inspect.Parameter.VAR_KEYWORD for param in sig.parameters.values()
    )


@dataclass
class RunReport:
    """Summary report produced by a queue run."""

    advanced: list[str] = field(default_factory=list)
    at_gate: list[str] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)
    code_changes: list[Path] = field(default_factory=list)
    # Topics paused until a model of their chain returns from quota rest.
    waiting_model: list[str] = field(default_factory=list)
    # Topics paused waiting for a doctor question outside formal approval gates.
    waiting_doctor: list[str] = field(default_factory=list)
    outcomes: dict[str, list[AgentOutcome]] = field(default_factory=dict)


def _record_outcome(report: RunReport, slug: str, outcome: AgentOutcome) -> None:
    with _REPORT_LOCK:
        report.outcomes.setdefault(slug, []).append(outcome)


WAITING_MODEL_FILE = "waiting-model.txt"


def waiting_until(root: Path, slug: str) -> datetime | None:
    """When a topic paused for quota may run again; None if unknown or not paused."""
    try:
        raw = holds.read(holds.path_for(root, slug), "model_until")
        return decision._timestamp(raw) if raw else None
    except (OSError, ValueError, TypeError, yaml.YAMLError):
        return None


def _mark_advanced(root: Path, slug: str, report: RunReport) -> None:
    """Record progress and drop a stale block note from an earlier run."""
    with _REPORT_LOCK:
        if slug not in report.advanced:
            report.advanced.append(slug)
        holds.clear_block(root, slug)


def _mark_blocked(
    root: Path,
    slug: str,
    reason: str,
    report: RunReport,
    *,
    log_path: Path | None = None,
    failure: incidents.Incident | None = None,
    error: BaseException | None = None,
    station: str = "runner",
) -> None:
    with _REPORT_LOCK:
        if slug not in report.blocked:
            report.blocked.append(slug)
        blocked_file = root / "topics" / "logs" / slug / "blocked.txt"
        detail = (
            f"{reason}\nlog_path: {log_path}\n"
            if log_path is not None
            else f"{reason}\n"
        )
        from healthvideo.workflows.external_revision import external_revision_id

        project_dir = root / 'projects' / slug
        revision = external_revision_id(project_dir)
        active = revision or _active_revision_id(project_dir)
        if failure is None:
            failure = (
                incidents.exception_incident(error, revision=active, station=station)
                if error is not None else
                incidents.Incident(active, station, "runner.blocked", _step_default_target(station),
                                   "", "content_quality", reason)
            )
        if log_path is not None and str(log_path) not in failure.evidence:
            failure = replace(failure, evidence=(*failure.evidence, str(log_path)))
        if revision is not None:
            detail = yaml.safe_dump({'revision': revision, 'reason': reason,
                                     'log_path': str(log_path) if log_path else None},
                                    allow_unicode=True, sort_keys=False)
        incidents.write_blocked(blocked_file, detail, failure)


def _unused_answers(project_dir: Path) -> str | None:
    """Why a writer rewrite is unfinished: expert answers still waiting in questions.yaml."""
    try:
        if expert.answered_questions(project_dir):
            return (
                "biên kịch chưa đưa câu trả lời của chuyên gia vào kịch bản "
                f"(còn câu đã trả lời trong {expert.QUESTIONS})"
            )
    except (OSError, TypeError, ValueError) as exc:
        return f"câu hỏi của biên kịch lỗi: {exc}"
    return None


def _expert_unfinished(project_dir: Path, deps: RunDeps, state: WorkflowState) -> str | None:
    """Why a research step is not done yet (spec 5.8), or None."""
    if state == WorkflowState.DRAFT_READY:
        try:
            if expert.open_questions(project_dir):
                return f"chuyên gia chưa trả lời hết câu hỏi trong {expert.QUESTIONS}"
        except (OSError, TypeError, ValueError) as exc:
            return f"câu hỏi của biên kịch lỗi: {exc}"
        return None
    if not deps.expert_brief_ready(project_dir):
        return f"chưa có {expert.EXPERT_BRIEF}: bước research chưa xong"
    if state in {WorkflowState.EVIDENCE_READY, WorkflowState.NEEDS_MEDICAL_REVISION} and (
        project_dir / "project.yaml"
    ).is_file():
        try:
            if expert.open_questions(project_dir):
                return f"chuyên gia chưa trả lời hết câu hỏi trong {expert.QUESTIONS}"
        except (OSError, TypeError, ValueError) as exc:
            return f"câu hỏi của biên kịch lỗi: {exc}"
    return None


def _record_code_changes(
    root: Path,
    slug: str,
    deps: RunDeps,
    report: RunReport,
    before: dict[str, str] | None = None,
    *,
    role: str | None = None,
) -> None:
    if before is not None and deps.code_snapshot is not None:
        after = deps.code_snapshot(root)
        paths = [
            Path(path) for path in dict.fromkeys([*after, *before])
            if before.get(path) != after.get(path)
        ]
    else:
        paths = deps.changed_code_paths(root)
    new_paths: list[Path] = []
    with _REPORT_LOCK:
        for raw_path in paths:
            path = Path(raw_path)
            is_new = path not in report.code_changes
            if is_new:
                report.code_changes.append(path)
            if path not in new_paths and (before is not None or is_new):
                new_paths.append(path)
        if not new_paths:
            return

        review_file = root / "topics" / "code-review.yaml"
        existing_entries: list[dict[str, Any]] = []
        if review_file.exists():
            data = read_yaml(review_file)
            raw_entries = data.get("entries", [])
            if isinstance(raw_entries, list):
                existing_entries = list(raw_entries)

        guard_shared = (root / ".git").exists() and (role is None or role not in CODE_WRITER_ROLES)
        timestamp = datetime.now(UTC).isoformat()
        for path in new_paths:
            norm = path.as_posix()
            row: dict[str, Any] = {
                "path": norm,
                "slug": slug,
                "at": timestamp,
            }
            if guard_shared and norm.startswith(SHARED_CODE_PREFIXES):
                row["shared_code_violation"] = True
            existing_entries.append(row)
        write_yaml_atomic(
            review_file,
            {
                "version": 1,
                "entries": existing_entries,
            },
        )


def _quarantine_review(project_dir: Path, step: str, log_dir: Path) -> None:
    """A prior invocation's unconsumed score is diagnostic, never a fresh review.

    Moving the file gives this invocation an empty output slot. Existing review
    validation then requires a newly written report for the captured input hash;
    timestamps and repeated report text cannot establish that relationship.
    """
    report = resolve_project_layout(project_dir).artifact_root / f"reviews/{step.replace('_', '-')}.yaml"
    if report.is_file():
        archive = log_dir / "review-artifacts" / f"{step}-{uuid4().hex}.yaml"
        archive.parent.mkdir(parents=True, exist_ok=True)
        report.rename(archive)


def _snapshot_review_file(
    revision: Path, step: str, log_dir: Path,
) -> tuple[Path, bytes | None, tuple[int, int, int] | None, tuple[int, int] | None]:
    """Copy an existing review report to diagnostics while keeping the canonical file on disk."""
    report = revision / f"reviews/{step.replace('_', '-')}.yaml"
    if not report.is_file():
        return report, None, None, None
    raw = report.read_bytes()
    st = report.stat()
    archive = log_dir / "review-artifacts" / f"{step}-{uuid4().hex}.yaml"
    archive.parent.mkdir(parents=True, exist_ok=True)
    archive.write_bytes(raw)
    return report, raw, (st.st_mtime_ns, st.st_ino, st.st_size), (st.st_atime_ns, st.st_mtime_ns)


def _review_file_untouched(
    path: Path, prior_bytes: bytes | None, prior_sig: tuple[int, int, int] | None,
) -> bool:
    if not path.is_file():
        return True
    if prior_bytes is None or prior_sig is None:
        return False
    st = path.stat()
    return (st.st_mtime_ns, st.st_ino, st.st_size) == prior_sig and path.read_bytes() == prior_bytes


def _restore_prior_review(
    prior: tuple[Path, bytes, tuple[int, int] | None] | None,
) -> None:
    if prior is not None:
        path, raw, times = prior
        _restore_file_if_changed(path, raw, times)


def _r5_prompt_block(step: str, slug: str, *, is_pb: bool = False) -> str:
    if step in {"draft", "revise_medical"}:
        return (
            "## Revision này dùng chuẩn R5 (quality_profile: r5_v1)\n"
            "- Revision này đã ghim chuẩn chất lượng R5 (`workflow/standards.yaml` -> `quality_standard.profile: r5_v1`).\n"
            "- Bắt buộc viết theo hợp đồng R5: mở đầu 2–4 câu hỏi có ID rõ ràng, chia từng khối sâu bám sát câu hỏi + 1 câu chốt ngắn (<= 8 từ, không đưa Markdown vào TTS), có ít nhất 1 khối cập nhật chuyên môn (nêu rõ nguồn/ngày tìm, hoặc nguồn mới nhất tìm được nếu chưa có cập nhật mới), và đoạn recap trả lời đủ các câu hỏi theo đúng thứ tự.\n"
            "- Mọi khẳng định y khoa (gồm câu chốt và cập nhật) phải gắn `claim_id` thật trong `evidence/ledger.yaml`; thiếu bằng chứng thì ghi `script/questions.yaml`."
        )
    if step == "storyboard_design":
        return (
            "## Revision này dùng chuẩn R5 (quality_profile: r5_v1)\n"
            "- Revision này đã ghim chuẩn chất lượng R5 (`workflow/standards.yaml` -> `quality_standard.profile: r5_v1`).\n"
            "- `storyboard/storyboard.yaml` BẮT BUỘC khai `quality_profile: r5_v1` và `r5_contract` (`questions` 2–4 câu khớp `hook_line_id`/`answer_line_ids` trong `script/script.yaml`; `blocks` có `line_ids`, `question_ids`, `takeaway_line_id`, ít nhất 1 khối `professional_update: true`).\n"
            "- Mỗi scene BẮT BUỘC có `shots` dùng component trong registry (`ScaleChain`, `ZoomChain`, `TakeawayCard`, `VnLabSheet`, `ReferenceDistribution`, `CreditCard`, `R5LiverLeakSignature`, `StoryShot`"
            + (", `MythOpener`" if is_pb else "")
            + "), anchor cụm thật, `actions`/`text_windows` đạt D1/D2 (cấm tab layout):\n"
            "  - `StoryShot`: bối cảnh đời thường, **có hình minh họa nội dung** (`asset_paths` hoặc `illustration`/`whiteboard`), **không chỉ gắn mỗi mascot**. "
            + (
                "`MythOpener`: cảnh mở đầu mẹo sai cho series PB (tự vẽ nhân vật người mách mẹo + dấu SAI đỏ chậm nhất giây 4, không cần ảnh nguồn/giấy phép). "
                if is_pb
                else ""
            )
            + "`TakeawayCard`: câu hỏi/chốt ≤8 từ. `ScaleChain`/`ZoomChain`: cơ chế nhiều tầng. `VnLabSheet`: bảng xét nghiệm. `R5LiverLeakSignature`: rò rỉ men gan (≥3 actions). `CreditCard`: ghi công cuối.\n"
            "  - `ReferenceDistribution`: chỉ dùng khi lời đọc có số liệu phân bố/ngưỡng khớp nhãn số trong `text_windows`; không dùng để đổi chữ (thay bằng `TakeawayCard`/`StoryShot`/`ScaleChain`).\n"
            "  - Cấm action giữ chỗ (`khung_hinh_dan_chuyen`, `chuyen_nhip_y_N`, `lam_ro_y_chinh_N`, `canh_SXX_N`), cấm mã nội bộ (`Q1`/`C01`/`S01`/`N01`/`SH01`) trong `text_windows`. Cấm đặt thông tin nghiên cứu (năm, cỡ mẫu, tên hướng dẫn) lên sơ đồ cơ chế giải phẫu.\n"
            f"- Asset y khoa/giải phẫu phải lấy từ `assets/r5/catalog.yaml` (dàn từ thư viện repo bằng `healthvideo step stage-r5-assets {slug} --catalog library/medanim/<chủ đề>/assets.yaml --ids <id,...>`, không chép hash tay, không tải mạng) và khai báo đầy đủ trong `assets/asset-manifest.yaml`."
        )
    if step == "shorts_plan":
        return (
            "## Revision này dùng chuẩn R5 (quality_profile: r5_v1)\n"
            "- Revision này đã ghim chuẩn chất lượng R5 (`workflow/standards.yaml` -> `quality_standard.profile: r5_v1`).\n"
            "- Kế hoạch clip dọc 9:16 phải bám `r5_contract` (câu hỏi/khối/câu chốt) và `shots` trong `storyboard/storyboard.yaml`; giữ nguyên tiến triển nhân quả và `safety_caveat`, không ép đổi subject theo quota cũ, không crop mù từ 16:9, giữ phụ đề 9:16 trong vùng an toàn."
        )
    return ""


_DIAGNOSIS_ONLY_RE = re.compile(
    r'[^.]*(?:lượt chẩn đoán này|trong (?:vòng|lượt) này)\s+chỉ\s+(?:đọc và\s+)?ghi báo cáo[^.]*\.?',
    re.IGNORECASE,
)

FIX_LEDGER_FILE = "fix-ledger.yaml"
_ISSUE_TOKEN_RE = re.compile(r"\b(?:PR|SR|VR)\d+-\d+\b|\bL\d+\b")


def fix_ledger_path(root: Path, slug: str) -> Path:
    return root / "topics" / "logs" / slug / FIX_LEDGER_FILE


def read_fix_ledger(root: Path, slug: str) -> list[dict[str, Any]]:
    path = fix_ledger_path(root, slug)
    if not path.is_file():
        return []
    try:
        data = read_yaml(path)
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return []
    entries = data.get("entries") if isinstance(data, Mapping) else None
    return [dict(item) for item in entries if isinstance(item, Mapping)] if isinstance(entries, list) else []


def record_fix_attempt(
    root: Path,
    slug: str,
    *,
    revision: str,
    step: str,
    owner_role: str,
    scenes: Sequence[str] = (),
    issues: Sequence[str] = (),
    outcome: Literal["accepted", "rejected", "no_change"],
    rejection: str = "",
) -> dict[str, Any]:
    """Append one fixer attempt outcome to ``topics/logs/<slug>/fix-ledger.yaml``."""
    entry: dict[str, Any] = {
        "at": datetime.now(UTC).isoformat(),
        "revision": str(revision),
        "step": str(step),
        "owner_role": str(owner_role),
        "scenes": sorted({str(item).strip() for item in scenes if str(item).strip()}),
        "issues": sorted({str(item).strip() for item in issues if str(item).strip()}),
        "outcome": outcome,
        "rejection": str(rejection or "").strip(),
    }
    path = fix_ledger_path(root, slug)
    with _topic_lock(slug):
        entries = read_fix_ledger(root, slug)
        entries.append(entry)
        write_yaml_atomic(path, {"version": 1, "entries": entries})
    return entry


def rejected_fix_entries(
    root: Path,
    slug: str,
    *,
    revision: str,
    step: str,
) -> list[dict[str, Any]]:
    return [
        row for row in read_fix_ledger(root, slug)
        if row.get("revision") == revision
        and row.get("step") == step
        and row.get("outcome") == "rejected"
    ]


FIX_LEDGER_PROMPT_LIMIT = 3
FIX_LEDGER_MAX_BYTES = 1200
_FIX_LEDGER_REASON_CHARS = 180


def _fix_ledger_prompt_block(root: Path, slug: str, *, revision: str, step: str) -> str:
    rejected = [
        row for row in read_fix_ledger(root, slug)
        if row.get("revision") == revision
        and row.get("step") == step
        and row.get("outcome") in {"rejected", "no_change"}
    ]
    if not rejected:
        return ""
    ledger_pointer = f"topics/logs/{slug}/fix-ledger.yaml"
    recent = rejected[-FIX_LEDGER_PROMPT_LIMIT:]
    lines = ["## Các lượt sửa trước đã bị trả về (KHÔNG lặp lại cùng cách)"]
    seen_keys: set[tuple[str, str]] = set()
    for row in reversed(recent):
        raw_scenes = list(row.get("scenes") or ())
        if len(raw_scenes) > 8:
            scenes = f"{', '.join(raw_scenes[:6])} … (+{len(raw_scenes) - 6})"
        else:
            scenes = ", ".join(raw_scenes) or "(không nêu cảnh)"
        issues = ", ".join(row.get("issues") or ()) or "(không nêu mã issue)"
        reason = " ".join(str(row.get("rejection") or "").split()) or "(không rõ lý do)"
        if len(reason) > _FIX_LEDGER_REASON_CHARS:
            reason = reason[: _FIX_LEDGER_REASON_CHARS - 3].rstrip() + "..."
        dedup_key = (scenes, reason)
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        status_label = "không đổi tệp vì:" if row.get("outcome") == "no_change" else "bị trả về vì:"
        lines.append(
            f"- [{row.get('at', '')}] vai={row.get('owner_role', '')} | cảnh={scenes} "
            f"| mục={issues} | {status_label} {reason}"
        )
    omitted = len(rejected) - len(recent)
    if omitted > 0:
        lines.append(f"- … còn {omitted} lượt cũ hơn trong `{ledger_pointer}`.")
    return truncate_utf8("\n".join(lines), FIX_LEDGER_MAX_BYTES, pointer=ledger_pointer)


def _extract_fix_context(
    root: Path,
    project_dir: Path,
    step: str,
    *,
    extra_text: str = "",
) -> tuple[list[str], list[str]]:
    scenes: set[str] = set()
    issues: set[str] = set()
    guidance = _active_leader_guidance(root, project_dir)
    texts: list[str] = [extra_text]
    if guidance and guidance.get("step") == step:
        texts.append(str(guidance.get("brief") or ""))
        texts.append(str(guidance.get("validation_feedback") or ""))
        for item in guidance.get("scenes") or ():
            if isinstance(item, str) and item.strip():
                scenes.add(item.strip())
    if step == "revise_product":
        allowed_scenes, _ = _allowed_revise_product_scope(root, project_dir)
        scenes.update(allowed_scenes)
    if (project_dir / "project.yaml").is_file():
        try:
            rev = resolve_project_layout(project_dir).artifact_root
            if step in {"revise_product", "revise_production"}:
                log_path = rev / product_review.LOG
                if log_path.is_file():
                    rounds = (read_yaml(log_path) or {}).get("rounds") or []
                    if rounds:
                        latest = rounds[-1]
                        statuses = latest.get("issue_statuses") or {}
                        for iss in latest.get("issues") or ():
                            code = str(iss.get("issue_id") or "").strip()
                            if code and statuses.get(code, "still_open") == "still_open":
                                issues.add(code)
                                texts.append(str(iss.get("at") or ""))
            if step in {"draft", "revise_medical"}:
                log_path = rev / "reviews/script-review-log.yaml"
                if log_path.is_file():
                    rounds = (read_yaml(log_path) or {}).get("rounds") or []
                    if rounds:
                        latest = rounds[-1]
                        statuses = latest.get("issue_statuses") or {}
                        for iss in latest.get("issues") or ():
                            code = str(iss.get("issue_id") or "").strip()
                            if code and statuses.get(code, "still_open") == "still_open":
                                issues.add(code)
                                texts.append(str(iss.get("where") or iss.get("at") or ""))
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            pass
    for chunk in texts:
        if chunk:
            scenes.update(_SCENE_TARGET_RE.findall(chunk))
            issues.update(_ISSUE_TOKEN_RE.findall(chunk))
    return sorted(scenes), sorted(issues)


def _has_failed_visual_review(project_dir: Path) -> bool:
    if not (project_dir / "project.yaml").is_file():
        return False
    try:
        rev = resolve_project_layout(project_dir).artifact_root
        budget_path = rev / review_budget.LEDGER
        if budget_path.is_file():
            ledger = read_yaml(budget_path) or {}
            visual_events = (ledger.get("stages") or {}).get("visual") or []
            if any((ev.get("recorded_result") or {}).get("passed") is False for ev in visual_events):
                return True
        vr_path = rev / "reviews/visual-review.yaml"
        if vr_path.is_file():
            vr = read_yaml(vr_path) or {}
            if vr.get("passed") is False:
                return True
            for row in vr.get("scenes") or vr.get("candidates") or ():
                if isinstance(row, Mapping) and row.get("decision") == "reject":
                    return True
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return False
    return False


def _is_needs_asset_failure(project_dir: Path, failure: incidents.Incident) -> bool:
    """Use repair_service._detect_needs_asset so runner never opens dev tickets for missing assets."""
    from healthvideo.workflows.repair_service import _detect_needs_asset

    try:
        layout = resolve_project_layout(project_dir)
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return False
    return _detect_needs_asset(layout, failure) is not None


def _is_fixer_turn(
    root: Path,
    project_dir: Path,
    step: str,
    *,
    rewriting: bool = False,
    answering: bool = False,
    guidance: Mapping[str, Any] | None = None,
) -> bool:
    if step in {"script_review", "visual_review", "product_review", "research"}:
        return False
    if step == "revise_product" and product_review.r5_guidance_incident(project_dir, guidance):
        return False
    if step in {"revise_medical", "revise_production", "revise_product"}:
        return True
    if step == "draft" and rewriting and not answering:
        return True
    if step == "storyboard_design" and (project_dir / "project.yaml").is_file():
        try:
            rev = resolve_project_layout(project_dir).artifact_root
            if (rev / "reviews/storyboard-rework.yaml").is_file() or _has_failed_visual_review(project_dir):
                return True
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            pass
    if guidance and guidance.get("step") == step:
        source = str(guidance.get("source") or "")
        if (
            guidance.get("validation_feedback")
            or source in {"repair-validation", "repair-needs-asset", "doctor-escalation", "leader-repair"}
            or source.startswith("playbook:")
        ):
            return True
    return False


_PREFERRED_SUMMARY_RE = re.compile(
    r"returned_out_of_scope|Tệp đã sửa|Trả điều phối viên|Cần mở phạm vi", re.IGNORECASE,
)


def _snapshot_fix_targets(
    project_dir: Path,
    step: str,
    *,
    product_before: Mapping[str, bytes] | None = None,
) -> dict[str, str]:
    rev = project_dir
    if (project_dir / "project.yaml").is_file():
        try:
            rev = resolve_project_layout(project_dir).artifact_root
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            rev = project_dir
    candidates: set[Path] = {rev / "storyboard/storyboard.yaml"}
    parts_dir = rev / "storyboard/parts"
    if parts_dir.is_dir():
        candidates.update(parts_dir.glob("*.yaml"))
    if step == "revise_product":
        repo = project_dir.parent.parent
        try:
            current_repair = product_review.repair_files(project_dir, include_guidance=False)
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            current_repair = {}
        for rel in current_repair:
            candidates.add(repo / rel)
        if product_before:
            for rel in product_before:
                if rel != "leader-guidance.yaml" and not rel.endswith("/leader-guidance.yaml"):
                    candidates.add(repo / rel)
    elif step == "revise_production":
        for folder in ("assets", "posts"):
            target_dir = rev / folder
            if target_dir.is_dir():
                candidates.update(target_dir.glob("*.yaml"))
    elif step in {"revise_medical", "draft"}:
        candidates.update({rev / "script/script.yaml", rev / "script/questions.yaml"})
    elif step == "storyboard_design":
        candidates.add(rev / "assets/asset-manifest.yaml")
    elif step == "posts":
        candidates.add(rev / "posts/posts.yaml")
    elif step == "voice_prep":
        candidates.add(rev / "script/voice-prep.yaml")
    elif step == "shorts_plan":
        candidates.add(rev / "posts/shorts-plan.yaml")

    snapshots: dict[str, str] = {}
    for path in sorted(candidates):
        if not path.is_file():
            continue
        key = path.relative_to(rev).as_posix() if path.is_relative_to(rev) else path.as_posix()
        snapshots[key] = sha256_file(path)
    return snapshots


def _extract_agent_reason(log_path: Path | None) -> str:
    fallback = "Agent không thay đổi tệp đích nào."
    if log_path is None or not log_path.is_file():
        return fallback
    try:
        with log_path.open("rb") as stream:
            end = stream.seek(0, os.SEEK_END)
            stream.seek(max(0, end - 16_384))
            raw_text = stream.read(16_384).decode("utf-8", errors="replace")
    except OSError:
        return fallback
    lines = raw_text.splitlines()
    marker_idx: int | None = None
    for idx, line in enumerate(lines):
        if line.strip().casefold().startswith("tokens used"):
            marker_idx = idx
    if marker_idx is None:
        for idx, line in enumerate(lines):
            if line.strip().casefold() in {"codex", "codex:", "assistant", "assistant:", "[assistant]"}:
                marker_idx = idx
    tail = lines[marker_idx + 1:] if marker_idx is not None else lines

    def _keep_lines(chunk: list[str]) -> list[str]:
        kept: list[str] = []
        for raw_line in chunk:
            stripped = raw_line.strip()
            if not stripped:
                continue
            if stripped.casefold().startswith("tokens used"):
                continue
            if re.fullmatch(r"[\d,\s]+", stripped):
                continue
            if stripped.startswith(("diff --git ", "index ", "--- ", "+++ ", "@@ ")):
                continue
            if stripped in {"```", "---", "==="}:
                continue
            kept.append(stripped)
        return kept

    filtered = _keep_lines(tail)
    if not filtered:
        filtered = _keep_lines(lines)
    if not filtered:
        return fallback
    preferred_idx = next(
        (idx for idx, line in enumerate(filtered) if _PREFERRED_SUMMARY_RE.search(line)),
        None,
    )
    selected = filtered[preferred_idx:] if preferred_idx is not None else filtered[-6:]
    summary = " ".join(" ".join(selected).split())
    if not summary:
        return fallback
    if len(summary) > 300:
        return summary[:297].rstrip() + "..."
    return summary


def _record_deferred_fix_outcome(
    root: Path,
    slug: str,
    project_dir: Path,
    step: str,
    invoke_meta: Mapping[str, Any] | None,
    *,
    accepted: bool,
    outcome: Literal["accepted", "rejected", "no_change"] | None = None,
    rejection: str = "",
) -> None:
    if not invoke_meta or not (invoke_meta.get("is_fixer") or step == "revise_product"):
        return
    owner_role = str(invoke_meta.get("owner_role") or "")
    if not owner_role:
        try:
            owner_role = load_company().scope_role_for_step(step).id
        except (KeyError, ValueError):
            return
    resolved_outcome: Literal["accepted", "rejected", "no_change"]
    if outcome is not None:
        resolved_outcome = outcome
    elif not accepted:
        resolved_outcome = "rejected"
    elif invoke_meta.get("target_changed") is False:
        resolved_outcome = "no_change"
        rejection = rejection or str(invoke_meta.get("agent_reason") or "Agent không thay đổi tệp đích nào.")
    else:
        resolved_outcome = "accepted"
    scenes, issues = _extract_fix_context(root, project_dir, step, extra_text=rejection)
    record_fix_attempt(
        root,
        slug,
        revision=_active_revision_id(project_dir),
        step=step,
        owner_role=owner_role,
        scenes=scenes,
        issues=issues,
        outcome=resolved_outcome,
        rejection=rejection,
    )


def _execution_brief(brief: str) -> str:
    """Drop the diagnosis round's own read-only limit; it must not bind the executing step."""
    return _DIAGNOSIS_ONLY_RE.sub('', ' '.join(brief.split())).strip()


def _build_step_prompt(
    root: Path,
    deps: RunDeps,
    entry: QueueEntry,
    project_dir: Path,
    step: str,
    *,
    rewriting: bool = False,
    answering: bool = False,
    role: Role | None = None,
    use_fixer: bool = False,
    visual_batch: visual_review.InspectionBatch | None = None,
) -> str:
    is_pb = is_myth_rebuttal_series(root, entry.slug)
    prompt_fields: dict[str, str] = {
        "project": str(project_dir),
        "slug": entry.slug,
        "title": entry.title,
        "question": entry.question,
        "doctor_note": entry.doctor_note or "",
        "distribution": project_distribution(project_dir),
        "pb_series": "Có (series PB — phản biện mẹo dân gian)" if is_pb else "Không",
    }
    if step.startswith("revise_") or step in {"draft", "script_review", "storyboard_design"}:
        prompt_fields["reject_note"] = deps.reject_note(project_dir) or ""
    if step == "revise_product":
        rev_notes = product_review.revision_notes(project_dir)
        leader_prefix = "- Yêu cầu điều phối từ Leader: "
        if leader_prefix in rev_notes and len(rev_notes.encode("utf-8")) > BRIEF_MAX_BYTES:
            guidance_pointer = f"topics/logs/{entry.slug}/leader-guidance.yaml"
            # Preserve the trailing allowed-scenes / medical-lock note while capping the duplicated leader brief.
            marker = "\nCảnh được phép sửa trong storyboard/assets:"
            head, sep, tail = rev_notes.partition(marker)
            head = truncate_utf8(head, 1536, pointer=guidance_pointer)
            rev_notes = f"{head}{sep}{tail}" if sep else truncate_utf8(rev_notes, BRIEF_MAX_BYTES, pointer=guidance_pointer)
        prompt_fields["reject_note"] = rev_notes
    whole_draft_rework = (
        step == 'draft' and rewriting and not answering
        and change_request.whole_script_requested(project_dir, prompt_fields.get('reject_note', ''))
    )
    if (step == 'revise_medical' or whole_draft_rework) and (project_dir / 'project.yaml').is_file():
        prompt_fields['reject_note'] = rework.context(project_dir, prompt_fields['reject_note'])
    parts_note = ''
    if step == 'storyboard_design' and (project_dir / 'project.yaml').is_file():
        from healthvideo.workflows import storyboard_parts

        parts_root = resolve_project_layout(project_dir).artifact_root
        if storyboard_parts.enabled(parts_root):
            try:
                parts_note = storyboard_parts.prompt_context(parts_root)
            except (OSError, ValueError, TypeError, yaml.YAMLError) as exc:
                # Prompt previews may inspect an incomplete draft. Invocation preflight
                # rejects this input before any agent can be charged for it.
                parts_note = f'Chưa lập được danh sách cảnh; cần sửa đầu vào script: {exc}'
        else:
            prompt_fields['reject_note'] += '\n' + rework.storyboard_context(project_dir)
        from healthvideo.workflows import storyboard_design as storyboard_design_mod

        r5_findings = storyboard_design_mod.r5_contract_findings(parts_root)
        if r5_findings:
            r5_scenes = storyboard_design_mod.r5_contract_scenes(r5_findings)
            r5_summary = storyboard_design_mod.format_r5_contract_findings(
                r5_findings, revision_root=parts_root,
            )
            if r5_summary:
                prompt_fields['reject_note'] = (
                    prompt_fields.get('reject_note', '')
                    + f"\nTiêu chí trình bày R5 cần cải thiện ({', '.join(r5_scenes)}):\n"
                    + r5_summary
                )
    if rewriting and not whole_draft_rework:
        if not answering:
            from healthvideo.workflows.script_review import ensure_repair_baseline

            ensure_repair_baseline(project_dir)
        notes = expert.answer_notes(project_dir) if answering else revision_notes(project_dir)
        prompt_fields["reject_note"] = f"{notes}\n{prompt_fields.get('reject_note', '')}".strip()
    if step == 'script_review':
        prompt_fields['reject_note'] += ('\n' + previous_review_notes(project_dir)
            + '\nGhi key_points 5–10 mục bằng tiếng Việt, chọn các câu dễ sai hoặc dễ gây hại nhất '
            'cho người xem (số liệu, liều, lời khuyên hành động, suy diễn vượt nguồn, câu dễ hiểu nhầm); '
            'mỗi mục có where là ID dòng thật không trùng, claim_id nếu có trong evidence/ledger.yaml, '
            'point tóm tắt khẳng định/lời khuyên tối đa 40 từ, và risk giải thích vì sao bác sĩ cần xem; '
            'bác sĩ chỉ đọc các điểm này thay vì cả bài.')
    if step in {"draft", "storyboard_design", "revise_product", "revise_production"}:
        block = holds.block(root, entry.slug)
        if block:
            diagnostic = _sanitize_reason(RuntimeError(block['reason']))
            diagnostic_short = truncate_utf8(
                diagnostic, 2048, pointer=f"topics/logs/{entry.slug}/blocked.txt",
            )
            prompt_fields['reject_note'] = (prompt_fields.get('reject_note', '')
                                           + '\nLỗi kiểm tra cần sửa trong phạm vi bước này: '
                                           + diagnostic_short)
    prompt = render_prompt(step, company=deps.company, role=role, use_fixer=use_fixer, **prompt_fields)
    from healthvideo.workflows import script_review

    protocol = script_review if step in {'script_review', 'draft'} else product_review
    incremental = (protocol.incremental_context(project_dir, writer=step in {'draft', 'revise_product'})
                   if (project_dir / 'project.yaml').is_file()
                   and (step in {'script_review', 'product_review', 'revise_product'}
                        or (step == 'draft' and rewriting and not answering and not whole_draft_rework)) else '')
    if incremental:
        reviewing = step in {'script_review', 'product_review'}
        schema = (script_review.ScriptReviewReport if step == 'script_review'
                  else product_review.ProductReviewReport)
        if reviewing:
            pb_header = (
                f'Series PB (phản biện mẹo dân gian): {prompt_fields["pb_series"]}\n'
                if is_pb else ''
            )
            output = (
                f'Chỉ ghi {_artifact_report_path(project_dir, step)} bằng Python với encoding="utf-8". '
                f'Schema báo cáo:\n'
                + json.dumps(schema.model_json_schema(), ensure_ascii=False)
            )
            prompt = (f'Project: {project_dir}\nBước: (`{step}`)\n'
                      f'{pb_header}'
                      f'Ghi chú bác sĩ: {entry.doctor_note or ""}\n'
                      f'Yêu cầu bác sĩ: {deps.reject_note(project_dir) or ""}\n'
                      f'{_CRITIC_REVIEW_INSTRUCTIONS}\n'
                      'Đây là vòng sửa/duyệt từng phần. Gói bên dưới là đầu vào chính; '
                      'không đọc lại toàn bộ bài để chấm lại từ đầu. Ngữ cảnh diff chỉ để đọc. '
                      'Chỉ kiểm issue mở và ảnh hưởng ngữ cảnh quanh chỗ sửa; xem tổng thể ngắn. '
                      'Không nêu lỗi mới ở phần không đổi trừ an toàn y khoa nghiêm trọng '
                      '(blocking_safety: true, ghi lý do cụ thể). Giữ issue_id và vị trí. '
                      'Trả issue_statuses bắt buộc là từ điển issue_id -> status '
                      '(resolved/still_open), không phải danh sách. Ví dụ YAML: '
                      'issue_statuses: {PR3-01: still_open, PR3-02: resolved}. overall ngắn. '
                      'Giữ điểm tiêu chí không có issue và các decisions chưa có chỉ dẫn xử lý. '
                      + ('Không cần ghi lại key_points nếu không đổi. ' if step == 'script_review' else '')
                      + 'Bắt buộc ghi YAML bằng Python encoding="utf-8" (không làm mất dấu tiếng Việt thành "?").\n'
                      + incremental + '\n' + output
                      + '\n## Quy tắc cứng\n' + '\n'.join(f'- {rule}' for rule in HARD_RULES))
        elif step == 'revise_product':
            owner_role = role or deps.company.scope_role_for_step(step)
            fixer_skills = (
                '\n\n' + fixer_skill_block(owner_role.id, deps.company).rstrip()
                if use_fixer and FIXER_ROLE in deps.company.roles
                else ''
            )
            output = (
                'Chỉ sửa phẫu thuật đúng phạm vi issue mở (fixable: true). '
                'Khóa cứng tuyệt đối `script/script.yaml`, `evidence/*`, `explainer/*`, '
                '`assets/license-ledger.yaml`, `script/outline.yaml` và các trường y khoa '
                '(`id`, `script_line_id`, `narration`, `claim_id`, `chapter_id`, `source_marker`, '
                '`source_card`, `evidence_highlight`) trong storyboard; không sửa cảnh ngoài danh sách. '
                'Ghi mọi file YAML bằng Python với encoding="utf-8". '
                'Không tự dựng video hay đổi trạng thái project; Python dựng lại ngay sau bước này.'
            )
            prompt = (f'Project: {project_dir}\nBước: (`{step}`)\n'
                      f'Ghi chú bác sĩ: {entry.doctor_note or ""}\n'
                      f'Yêu cầu bác sĩ: {deps.reject_note(project_dir) or ""}\n'
                      'Đây là vòng sửa phẫu thuật tại Trạm 12. Kỷ luật thợ dựng (`mục 5` Spec Style A): '
                      'không tự thêm hiệu ứng ngoài bộ động tác nhận diện để "cho sinh động".\n'
                      + incremental + '\n' + output + fixer_skills
                      + '\n\n## Quy tắc cứng\n' + '\n'.join(f'- {rule}' for rule in HARD_RULES))
        else:
            owner_role = role or deps.company.scope_role_for_step(step)
            fixer_skills = (
                '\n\n' + fixer_skill_block(owner_role.id, deps.company).rstrip()
                if use_fixer and FIXER_ROLE in deps.company.roles
                else ''
            )
            output = (
                'Chỉ sửa các dòng/phạm vi issue mở. Giữ nguyên từng byte ngoài phạm vi; '
                'không tự sửa dòng kề. Giữ id, thứ tự và metadata. '
                'Ghi file YAML bằng Python với encoding="utf-8". '
                'Dùng lệnh nộp của bước hiện hành sau khi sửa; không tự duyệt cổng.'
            )
            pb_header = (
                f'Series PB (phản biện mẹo dân gian): {prompt_fields["pb_series"]}\n'
                if is_pb else ''
            )
            prompt = (f'Project: {project_dir}\nBước: (`{step}`)\n'
                      f'{pb_header}'
                      f'Ghi chú bác sĩ: {entry.doctor_note or ""}\n'
                      f'Yêu cầu bác sĩ: {deps.reject_note(project_dir) or ""}\n'
                      'Đây là vòng sửa/duyệt từng phần. Gói bên dưới là đầu vào chính; '
                      'không đọc lại toàn bộ bài để chấm lại từ đầu. Ngữ cảnh diff chỉ để đọc.\n'
                      + incremental + '\n' + output + fixer_skills
                      + '\n\n## Quy tắc cứng\n' + '\n'.join(f'- {rule}' for rule in HARD_RULES))
        if step == 'product_review':
            prompt += (f'\nLấy bằng chứng hình hiện hành: healthvideo step review-frames {project_dir} --every 4. '
                       'Chờ lệnh xong, mở contact sheet của các cảnh có issue và cảnh kề; '
                       'xem tổng thể ngắn. Không nhận đã nghe âm thanh. '
                       'Đối chiếu QA/phát âm hiện hành khi issue liên quan âm thanh.')
    style_note = ""
    if step in {"product_review", "revise_product"} and (project_dir / "project.yaml").is_file():
        revision_dir = resolve_project_layout(project_dir).artifact_root
        if style_a_active(revision_dir):
            style_note = (
                "## Chuẩn phong cách áp dụng (Trạm 12)\n"
                "- Revision này đã ghim Chuẩn phong cách PYH — Hướng A trong `workflow/standards.yaml`: "
                "bắt buộc chấm đủ 7 tiêu chí (gồm `dung_phong_cach_pyh >= 7`) để qua Trạm 12."
            )
            if step == "revise_product":
                from healthvideo.domain.storyboard import MascotPose

                poses = ", ".join(pose.value for pose in MascotPose)
                style_note += (
                    "\n- Bộ kiểm yêu cầu `mascot_pose` hợp lệ ở hook, mỗi cảnh mở chương và outro bản dài. "
                    "Giữ tư thế hợp lệ khi đổi shot, bố cục hoặc tài sản mascot. "
                    f"Các tư thế hợp lệ gồm {poses}."
                )
        else:
            style_note = (
                "## Chuẩn phong cách áp dụng (Trạm 12)\n"
                "- Revision này được tạo TRƯỚC Chuẩn phong cách A (`workflow/standards.yaml` chưa ghim Chuẩn A): "
                "`dung_phong_cach_pyh` chỉ mang tính tham khảo/tùy chọn và KHÔNG chặn cổng Trạm 12 "
                "nếu 6 tiêu chí gốc (`hinh_khop_loi`, `hinh_ro`, `nhip_dung`, `am_thanh_phu_de`, `mo_ket`, `bai_dang`) "
                "đều đạt >= 7. Không yêu cầu dựng lại video cũ theo mascot Style A hay zoom kính lúp."
            )
    if step == "product_review":
        prompt += (
            "\nĐọc reviews/presentation-warnings.json để biết các cảnh có cảnh báo trình bày. "
            "Cổng video hiển thị các cảnh này để bác sĩ quyết định. "
            "Các cảnh báo này không làm trượt Trạm 12. "
            "Chấm các tiêu chí còn lại và vẫn báo mọi vấn đề y khoa hoặc kỹ thuật có bằng chứng.\n"
        )
    r5_note = ""
    presentation_contract_note = ""
    if step in {"draft", "revise_medical", "storyboard_design", "shorts_plan", "revise_product"} and (
        project_dir / "project.yaml"
    ).is_file():
        revision_dir = resolve_project_layout(project_dir).artifact_root
        if r5_active(revision_dir):
            if step in {"draft", "revise_medical", "storyboard_design", "shorts_plan"}:
                r5_note = _r5_prompt_block(step, entry.slug, is_pb=is_pb)
            if step in {"storyboard_design", "revise_product"}:
                from healthvideo.workflows import (
                    storyboard_design as storyboard_design_mod,
                )
                from healthvideo.workflows.gate_review import is_presentation_warning

                pc_findings = storyboard_design_mod.presentation_contract_findings(revision_dir)
                if step == "revise_product":
                    assigned, _ = _allowed_revise_product_scope(root, project_dir)
                    blocking_pc = [row for row in pc_findings if not is_presentation_warning(row.get("rule"))]
                    measure_scenes = (
                        sorted(assigned) if assigned else storyboard_design_mod.r5_contract_scenes(blocking_pc)
                    )
                else:
                    measure_scenes = storyboard_design_mod.r5_contract_scenes(pc_findings)
                if measure_scenes:
                    presentation_contract_note = (
                        "## Hợp đồng trình bày và số đo hiện tại\n"
                        + storyboard_design_mod.format_scene_measures(pc_findings, measure_scenes[:16])
                    )
    standards_block = prompt_block(root, slug=entry.slug, step=step)
    stale_visual_note = ''
    visual_scope_header = ''
    visual_scope_block = ''
    if step == 'visual_review' and (project_dir / 'project.yaml').is_file():
        visual_root = resolve_project_layout(project_dir).artifact_root
        stale_visual_note = prepare_stale_review(
            visual_root,
            asset_paths=visual_batch.asset_paths if visual_batch is not None else None,
        )
        visual_scope_header, visual_scope_block = visual_review.inspection_prompt_parts(
            visual_root,
            batch=visual_batch,
        )
    conference_note = ''
    if step == 'visual_review' and (project_dir / 'project.yaml').is_file():
        from healthvideo.workflows.conference_run import visual_closure_notes

        conference_note = visual_closure_notes(root, project_dir, _active_revision_id(project_dir))
    shorts_plan_note = ''
    if step == 'shorts_plan':
        problem = _shorts_plan_validation_problem(project_dir)
        if problem:
            shorts_plan_note = f'Lỗi kế hoạch short cần sửa trong phạm vi bước này: {problem}'
    guidance = _active_leader_guidance(root, project_dir)
    guidance_matches = bool(guidance and (not guidance.get("step") or guidance.get("step") == step))
    guidance_pointer = f"topics/logs/{entry.slug}/leader-guidance.yaml"
    guidance_note = (
        "## Hướng dẫn xử lý lỗi từ Điều phối viên trưởng\n"
        + truncate_utf8(_execution_brief(str(guidance["brief"])), BRIEF_MAX_BYTES, pointer=guidance_pointer)
        if guidance_matches and str(guidance.get("brief") or "").strip()
        else ""
    )
    if guidance and guidance.get("step") == step and guidance.get("validation_feedback"):
        feedback_text = truncate_utf8(
            str(guidance["validation_feedback"]), FEEDBACK_MAX_BYTES, pointer=guidance_pointer,
        )
        guidance_note = (
            (guidance_note + "\n\n" if guidance_note else "")
            + "Đầu ra trước bị trả lại:\n"
            + feedback_text
        )
    fix_ledger_note = (
        _fix_ledger_prompt_block(
            root, entry.slug, revision=_active_revision_id(project_dir), step=step,
        )
        if use_fixer
        else ""
    )
    extra_blocks = "\n\n".join(
        part
        for part in (
            style_note,
            r5_note,
            presentation_contract_note,
            standards_block.rstrip(),
            visual_scope_block,
            stale_visual_note,
            conference_note,
            shorts_plan_note,
            guidance_note,
            fix_ledger_note,
            parts_note,
        )
        if part
    )
    if extra_blocks:
        body, heading, rules = prompt.rpartition("## Quy tắc cứng")
        if heading:
            prompt = f"{body.rstrip()}\n\n{extra_blocks}\n\n{heading}{rules}"
        else:
            prompt = f"{prompt.rstrip()}\n\n{extra_blocks}\n"
    if visual_scope_header:
        prompt = f"{visual_scope_header}\n\n{prompt}"
    return prompt


def _artifact_report_path(project_dir: Path, step: str) -> Path:
    return resolve_project_layout(project_dir).artifact_root / f"reviews/{step.replace('_', '-')}.yaml"


_KEEP_SCRIPT_RE = re.compile(
    r"giữ\s+nguyên\s+(?:kịch\s+bản|script)|không\s+sửa\s+(?:kịch\s+bản|script)"
    r"|keep\s+(?:approved\s+)?script\s+unchanged|no\s+script\s+change",
    re.IGNORECASE,
)
_SHORTS_HANDOFF_RE = re.compile(
    r"shorts-plan\.yaml|shorts_producer|cut\s+range|bàn\s+giao\s+shorts|clip\s+range",
    re.IGNORECASE,
)
_SCENE_TARGET_RE = re.compile(r"\b(S\d+|HOOK|OUTRO)\b")


def _active_revision_id(project_dir: Path) -> str:
    manifest = project_dir / "project.yaml"
    if not manifest.is_file():
        return "001"
    try:
        data = read_yaml(manifest)
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return "001"
    if not isinstance(data, Mapping):
        return "001"
    raw = data.get("active_revision", data.get("revision", "001"))
    rev = f"{raw:03d}" if type(raw) is int else str(raw or "001")
    return rev if re.fullmatch(r"\d{3}", rev) else "001"


def _step_default_target(step: str) -> incidents.Target:
    mapping = {
        "research": "evidence/ledger.yaml",
        "draft": "script/script.yaml",
        "revise_medical": "script/script.yaml",
        "script_review": "reviews/script-review.yaml",
        "storyboard_design": "storyboard/storyboard.yaml",
        "voice_prep": "script/voice-prep.yaml",
        "shorts_plan": "posts/shorts-plan.yaml",
        "posts": "posts/posts.yaml",
        "visual_review": "reviews/visual-review.yaml",
        "product_review": "reviews/product-review.yaml",
        "revise_product": "storyboard/storyboard.yaml",
        "revise_production": "storyboard/storyboard.yaml",
        "produce": "renders/render-manifest.json",
    }
    return incidents.Target(file=mapping.get(step))


# The retry fingerprint covers the common inputs, including normalized writer
# questions. Include the additional files each dispatch reads for its own task.
# Keep checkpoint counters and generated logs out of the incident identity.
_STATION_INPUTS = {
    "research": ("script/outline.yaml", "evidence/criteria.yaml", "evidence/selections.yaml",
                 "evidence/candidates.json"),
    "draft": ("reviews/scoped-medical-rework.yaml",),
    "revise_medical": ("reviews/scoped-medical-rework.yaml", "reviews/script-review-log.yaml",
                       "script/voice-prep.yaml"),
    "script_review": ("reviews/scoped-medical-rework.yaml", "reviews/style-lint.json"),
    "storyboard_design": ("reviews/storyboard-rework.yaml", "script/clip-plan.yaml", "script/voice-prep.yaml",
                          "posts/shorts-plan.yaml", "assets/asset-manifest.yaml", "assets/r5/catalog.yaml",
                          "storyboard/parts-metadata.yaml", "storyboard/parts/*.yaml"),
    "voice_prep": ("storyboard/storyboard.yaml", "assets/r5/catalog.yaml"),
    "shorts_plan": ("reviews/medical-approval.yaml", "assets/r5/catalog.yaml",
                    "reviews/presentation-warnings.json"),
    "visual_review": ("assets/r5/catalog.yaml", "reviews/medical-approval.yaml",
                      "renders/render-input.json", "renders/scene-timing.json"),
    "posts": ("reviews/medical-approval.yaml", "renders/scene-timing.json"),
    "produce": ("reviews/visual/candidates.yaml",),
    "product_review": ("renders/review-frames/**/index.json", "publish/subtitles.vi.srt", "renders/video.mp4",
                       "renders/clips/*", "reviews/motion-report.json", "renders/pronunciation-qa.json",
                       "reviews/presentation-warnings.json", "reviews/pronunciation-qa.json"),
    "revise_product": ("assets/asset-manifest.yaml", "posts/shorts-plan.yaml",
                       "reviews/medical-approval.yaml", "reviews/visual-review.yaml",
                       "reviews/presentation-warnings.json", "renders/scene-timing.json"),
    "revise_production": ("reviews/product-review-log.yaml", "reviews/visual-review.yaml",
                          "reviews/medical-approval.yaml", "renders/render-input*.json"),
    "submit_medical": ("script/**", "storyboard/storyboard.yaml", "storyboard/parts-metadata.yaml",
                       "assets/**", "evidence/**", "explainer/**", "posts/series-plan.yaml",
                       "reviews/script-review-log.yaml"),
    "submit_video": ("script/**", "storyboard/storyboard.yaml", "assets/**", "evidence/**", "explainer/**",
                     "posts/**", "reviews/medical-approval.yaml", "reviews/script-review-log.yaml",
                     "reviews/product-review-log.yaml", "reviews/video-qa.json", "reviews/pronunciation-qa.json",
                     "renders/*.json", "renders/video.mp4", "renders/clips/*"),
    "package": ("reviews/medical-approval.yaml", "reviews/video-approval.yaml", "posts/**",
                "renders/render-manifest.json", "renders/scene-timing.json", "renders/video.mp4"),
}

_STATION_PROFILE_INPUTS = {
    "draft": ("profiles/doctor-feedback.yaml", "profiles/voice.yaml"),
    "revise_medical": ("profiles/doctor-feedback.yaml", "profiles/voice.yaml"),
    "voice_prep": ("profiles/pronunciation.vi.yaml",),
    "produce": ("profiles/pronunciation.vi.yaml",),
    "posts": ("profiles/brand.vi.yaml",),
    "shorts_plan": ("topics/channel-insights.yaml",),
    "product_review": ("profiles/pronunciation.vi.yaml",),
    "submit_medical": ("profiles/voice.yaml", "profiles/pronunciation.vi.yaml"),
}


def _input_files(directory: Path, patterns: Sequence[str]) -> dict[str, Path]:
    return {
        path.relative_to(directory).as_posix(): path
        for pattern in patterns
        for path in directory.glob(pattern + "/*" if pattern.endswith("/**") else pattern)
        # Atomic writes expose a temporary sibling before replacing the input.
        if not (path.name.startswith(".") and path.suffix == ".tmp") and path.is_file()
    }


def _station_input_files(root: Path, project: Path, step: str) -> dict[str, Path]:
    revision, _ = _revision_root_or_error(project)
    if revision is None:
        return {}
    patterns = (*_STATION_INPUTS.get(step, ()), "workflow/standards.yaml")
    inputs = _input_files(revision, patterns)
    for path in _STATION_PROFILE_INPUTS.get(step, ()):
        if (root / path).is_file():
            inputs[path] = root / path
    if step == "submit_medical":
        metadata = "storyboard/parts-metadata.yaml"
        board = "storyboard/storyboard.yaml"
        if metadata in inputs and board in inputs:
            try:
                assembled = read_yaml(inputs[board])
                assembled.pop("scenes", None)
                # Repair may initialize parts by copying the already hashed board.
                if read_yaml(inputs[metadata]) == assembled:
                    inputs.pop(metadata)
            except (TypeError, ValueError, yaml.YAMLError):
                pass  # Keep malformed inputs in the fingerprint so repairs can unlock them.
    return inputs


def _produce_dispatch_fingerprint(root: Path, project: Path, brief: str) -> str:
    # Produce can overlap the posts branch. Preserve its existing fingerprint
    # inputs while excluding the writer's temporary files before opening them.
    revision_id = _active_revision_id(project)
    revision = project / "revisions" / revision_id
    patterns = (*production_retry._AGENT_INPUTS["produce"], "reviews/**/*rejected*.yaml",
                "reviews/**/*reopened*.yaml", "reviews/changes/*requested.yaml")
    inputs: dict[str, Any] = {
        name: sha256_file(path) for name, path in _input_files(revision, patterns).items()
    }
    if (revision / "workflow.yaml").is_file() and (reason := read_yaml(revision / "workflow.yaml").get("reason")):
        inputs["workflow.yaml"] = {"reason": reason}
    production_retry._collect_code_hashes(inputs, root, project, include_agent_inputs=True, station="produce")
    guidance = _leader_guidance_path(root, project.name)
    if guidance.is_file():
        inputs["leader-guidance.yaml"] = sha256_file(guidance)
    return canonical_json_hash({"step": "produce", "revision": revision_id, "prompt": brief, "files": inputs})


def agent_fingerprint(root: Path, project: Path, step: str, brief: str) -> str:
    base = (_produce_dispatch_fingerprint(root, project, brief) if step == "produce"
            else production_retry.agent_fingerprint(root, project, step, brief))
    inputs = {name: sha256_file(path) for name, path in _station_input_files(root, project, step).items()}
    if step in {"shorts_plan", "submit_medical", "submit_video", "package"}:
        distribution = project_distribution(project)
        if distribution:
            inputs["distribution"] = distribution
    return canonical_json_hash([base, inputs]) if inputs else base


def _agent_retry_status(root: Path, project: Path, step: str, brief: str, fingerprint: str, *,
                        now: datetime | None = None) -> dict[str, Any]:
    status = (agent_retry_status(root, project, step, fingerprint, now=now) if now is not None
              else agent_retry_status(root, project, step, fingerprint))
    if "kind" not in status or status["kind"] is not None:
        interrupted = ((status.get("incident") or {}).get("details") or {}).get("agent_interrupted")
        if interrupted and status["kind"] == "transient":
            deadline = status["retry_after"]
            return {**status, "allowed": bool(deadline and (now or production_retry._now())
                                              >= datetime.fromisoformat(deadline))}
        if not status["allowed"] and "incident" in status:
            failure = incidents.incident_from_data(status["incident"])
            if incidents.attempt_release_pending(root, project.name, failure):
                return {**status, "allowed": True}
        return status
    # Old retry rows contain only the original digest. Keep the existing hold
    # unless we can see a newly tracked input edited after the recorded attempt.
    legacy = production_retry.agent_fingerprint(root, project, step, brief)
    if fingerprint == legacy:
        return status
    prior = (agent_retry_status(root, project, step, legacy, now=now) if now is not None
             else agent_retry_status(root, project, step, legacy))
    if "incident" in prior:
        failure = incidents.incident_from_data(prior["incident"])
        latest = max((at for row in incidents.attempts_for(root, project.name, failure.key())
                      if row["outcome"] in {"failed", "validation_rejected", "locked_output_discarded"}
                      and (at := incidents._parse_iso_utc(row["at"])) is not None),
                     default=None)
        if latest and any(path.stat().st_mtime > latest.timestamp()
                          for path in _station_input_files(root, project, step).values()):
            return status
    return prior


def _matching_failed_incident(
    root: Path,
    slug: str,
    revision: str,
    station: str,
    input_hash: str,
) -> incidents.Incident | None:
    try:
        rows = incidents._read_journal(holds.path_for(root, slug))["incidents"]
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return None
    for row in reversed(rows):
        if not isinstance(row, Mapping):
            continue
        raw_inc = row.get("incident")
        if not isinstance(raw_inc, Mapping):
            continue
        if (
            raw_inc.get("revision") == revision
            and raw_inc.get("station") == station
            and raw_inc.get("input_hash") == input_hash
        ):
            attempts = row.get("attempts") or []
            if any(isinstance(a, Mapping) and a.get("outcome") in {"failed", "dispatched"} for a in attempts):
                try:
                    return incidents.incident_from_data(dict(raw_inc))
                except (KeyError, TypeError, ValueError):
                    return None
    return None


def _storyboard_only_product_guidance(guidance: dict[str, Any] | None) -> bool:
    return bool(guidance and guidance.get("step") == "revise_product" and (
        guidance.get("role") == "storyboard_director"
        or (guidance.get("source") == "case_conference" and not guidance.get("edits"))
        or (guidance.get("role") == "editor" and guidance.get("source") == "doctor-escalation"
            and guidance.get("question_id"))
    ))


_PARTS_VALIDATION_ARTIFACT = "storyboard/parts-validation.yaml"


def _is_parts_validation_guidance(guidance: dict[str, Any] | None) -> bool:
    return bool(guidance and guidance.get("step") == "storyboard_design"
                and guidance.get("source") == "auto-resolution"
                and (guidance.get("target") or {}).get("file") == _PARTS_VALIDATION_ARTIFACT)


def _guidance_target(guidance: Mapping[str, Any]) -> incidents.Target | None:
    if "target" in guidance:
        target = guidance["target"]
        return incidents.Target(**target) if isinstance(target, dict) else None
    return incidents.legacy_incident(str(guidance.get("brief") or "")).guidance_target


def _guidance_scenes(guidance: Mapping[str, Any]) -> set[str]:
    if "scenes" in guidance:
        return {scene for scene in guidance["scenes"] if _SCENE_TARGET_RE.fullmatch(scene)}
    if "target" in guidance:
        target = _guidance_target(guidance)
        return {target.scene} if target and target.scene else set()
    return set(_SCENE_TARGET_RE.findall(str(guidance.get("brief") or "")))


def _allowed_revise_product_scope(root: Path, project_dir: Path) -> tuple[set[str], bool]:
    """Return (allowed_scenes, allows_whole_storyboard) for active revise_product work."""
    guidance = _active_leader_guidance(root, project_dir)
    if guidance and _storyboard_only_product_guidance(guidance):
        from healthvideo.workflows.repair_service import existing_asset_assignment

        if failure := product_review.r5_guidance_incident(project_dir, guidance):
            return set(incidents.r5_presentation_scope(failure)), False
        if assignment := existing_asset_assignment(root, project_dir.name, guidance):
            return set(assignment[1]), False
        return _guidance_scenes(guidance), False
    allowed_scenes: set[str] = set()
    allows_whole_storyboard = False
    has_rounds = False
    if (project_dir / "project.yaml").is_file():
        try:
            rev = resolve_project_layout(project_dir).artifact_root
            rounds = product_review._cycle(rev)
            if not rounds:
                all_rounds = product_review._log(rev)["rounds"]
                latest = all_rounds[-1] if all_rounds else {}
            else:
                latest = rounds[-1]
            if latest:
                has_rounds = True
            fixable = [item for item in latest.get("issues", []) if item.get("fixable")]
            allowed_scenes.update(product_review._allowed_scene_ids(fixable))
            raw_guidance = product_review._revise_product_guidance(
                project_dir, _active_revision_id(project_dir), verify_input=False,
            )
            if not product_review._has_explicit_scoped_guidance(raw_guidance):
                allowed_scenes.update(product_review.checkpoint_r5_contract_scenes(rev))
            for item in fixable:
                for scope in item.get("edits", []):
                    if (
                        isinstance(scope, Mapping)
                        and str(scope.get("path", "")).endswith("storyboard.yaml")
                        and not _SCENE_TARGET_RE.findall(str(item.get("at", "")))
                    ):
                        allows_whole_storyboard = True
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            pass
    if guidance and guidance.get("step") == "revise_product":
        scenes = _guidance_scenes(guidance)
        allowed_scenes.update(scenes)
        if not scenes:
            target = _guidance_target(guidance)
            if target and target.file == "storyboard/storyboard.yaml":
                allows_whole_storyboard = True
            elif "target" not in guidance:
                allows_whole_storyboard |= incidents.legacy_incident(
                    str(guidance.get("brief") or ""),
                ).whole_storyboard
    elif not has_rounds:
        allows_whole_storyboard = True
    return allowed_scenes, allows_whole_storyboard


def _scene_visuals(board: bytes) -> dict:
    return {
        scene['id']: (
            scene.get('visual'), scene.get('asset_path'), scene.get('explainer_layer_id'),
            (scene.get('anatomy') or {}).get('subject'),
            tuple(ref['path'] for ref in scene.get('visual_assets', ())),
            tuple(
                (shot.get('kind'), shot.get('component'), tuple(shot.get('asset_paths', ())))
                for shot in (scene.get('shots') or scene.get('resolved_shots') or ())
            ),
        )
        for scene in yaml.safe_load(board)['scenes']
    }


def _rendered_scene_visuals(revision: Path) -> dict:
    try:
        return _scene_visuals((revision / 'renders/render-input.json').read_bytes())
    except (OSError, KeyError, TypeError, AttributeError, yaml.YAMLError):
        return {}


def _step_writable_checker(
    root: Path,
    project_dir: Path,
    step: str,
    role_id: str,
) -> Callable[[incidents.Target], bool]:
    """Return a Q3 writable predicate for ``step`` and ``role_id``."""
    allowed_product_scenes, whole_sb_product = (
        _allowed_revise_product_scope(root, project_dir)
        if step == "revise_product"
        else (set(), False)
    )

    def writable(target: incidents.Target) -> bool:
        path = (target.file or "").replace("\\", "/").lstrip("./")
        if not path:
            return True
        if path.startswith("/") or ":" in path or ".." in Path(path).parts:
            return False
        if path.startswith(("src/", "tools/")):
            return False
        if path.startswith("video/"):
            if step in {"revise_product", "revise_production"}:
                return path.startswith(product_review._VIDEO_SRC_DIRS) and path.endswith((".ts", ".tsx"))
            return False
        if step == "research":
            return path.startswith(("evidence/", "explainer/")) or path == expert.QUESTIONS
        if step in {"draft", "revise_medical"}:
            return path in {"script/script.yaml", "script/outline.yaml", expert.QUESTIONS}
        if step == "storyboard_design":
            return (
                path.startswith("storyboard/")
                or path in {"assets/asset-manifest.yaml", "script/clip-plan.yaml", "script/outline.yaml"}
            )
        if step == "voice_prep":
            return path == VOICE_PREP_ARTIFACT
        if step == "shorts_plan":
            return path == SHORTS_PLAN_ARTIFACT
        if step == "posts":
            return path == POSTS_ARTIFACT
        if step in {"script_review", "visual_review", "product_review"}:
            return path.startswith("reviews/")
        if step == "revise_product":
            if product_review._is_locked_medical_rel(path):
                return False
            if path == "storyboard/storyboard.yaml":
                if target.scene:
                    return target.scene in allowed_product_scenes
                return bool(allowed_product_scenes or whole_sb_product)
            return path in product_review._EDITABLE_REV_YAMLS
        if step == "revise_production":
            if product_review._is_locked_medical_rel(path):
                return False
            if path == "storyboard/storyboard.yaml":
                guidance = _active_leader_guidance(root, project_dir)
                if guidance and guidance.get("step") == "revise_production":
                    scenes = _guidance_scenes(guidance)
                    if scenes:
                        return bool(target.scene and target.scene in scenes)
                return target.scene is None
            return path in {POSTS_ARTIFACT, "assets/asset-manifest.yaml"}
        return role_id != ""

    return writable


def _missing_shorts_handoff(
    root: Path,
    project_dir: Path,
    entry: QueueEntry,
    deps: RunDeps,
) -> bool:
    if (not (project_dir / "project.yaml").is_file()
            or project_distribution(project_dir) in {SERIES_DISTRIBUTION, TIKTOK_FULL_DISTRIBUTION}):
        return False
    try:
        rev = resolve_project_layout(project_dir).artifact_root
    except (OSError, ValueError):
        return False
    if (rev / SHORTS_PLAN_ARTIFACT).is_file():
        return False
    texts: list[str] = [entry.doctor_note or "", deps.reject_note(project_dir) or ""]
    guidance = _active_leader_guidance(root, project_dir)
    if guidance and guidance.get("step") == "storyboard_design":
        target = _guidance_target(guidance)
        if target and target.file == SHORTS_PLAN_ARTIFACT:
            return True
    block = holds.block(root, entry.slug)
    if block:
        try:
            failure = incidents.read_blocked_incident(holds.path_for(root, entry.slug), _active_revision_id(project_dir))
            if failure is not None:
                if (failure.target.file == SHORTS_PLAN_ARTIFACT
                        or SHORTS_PLAN_ARTIFACT in (failure.details or {}).get("missing", ())):
                    return True
            elif incidents.legacy_incident(block["reason"]).shorts_handoff:
                return True
        except OSError:
            pass
    return any(_SHORTS_HANDOFF_RE.search(item) for item in texts if item)


def _recover_presentation_drift_for_runner(
    root: Path, project_dir: Path, slug: str,
) -> dict[str, Any]:
    from healthvideo.workflows import guidance

    outcome = product_review.recover_presentation_approval_drift(project_dir)
    if outcome.get("status") != "needs_revise_product":
        return outcome
    rev_id = _active_revision_id(project_dir)
    mismatched = list(outcome.get("mismatched_files") or ())
    target_file = mismatched[0] if mismatched else "storyboard/storyboard.yaml"
    reason = str(outcome.get("reason") or "Tệp trình bày lệch hash so với bản duyệt y khoa.")
    failure = incidents.Incident(
        rev_id,
        "revise_product",
        "presentation.approval_drift",
        incidents.Target(file=target_file),
        canonical_json_hash([rev_id, mismatched, reason]),
        "content_quality",
        message=reason,
        evidence=tuple(mismatched),
    )
    write_yaml_atomic(
        _leader_guidance_path(root, slug),
        {
            "guidance_version": guidance.VERSION,
            "origin": guidance.binding(project_dir, failure),
            "revision": rev_id,
            "role": "storyboard_director",
            "step": "revise_product",
            "brief": (
                f"Phục hồi tệp trình bày bị lệch sau lượt sửa trước ({', '.join(mismatched)}): "
                f"{reason}. Sửa lại đúng phạm vi trình bày và giữ nguyên trường y khoa khóa."
            ),
            "source": "auto-resolution",
            "target": {"file": target_file},
            "at": datetime.now(UTC).isoformat(),
        },
    )
    return {**outcome, "incident": failure}


def _handoff_invalid_storyboard_parts(
    root: Path, project_dir: Path, slug: str,
) -> tuple[str, incidents.Incident] | None:
    from healthvideo.domain.storyboard import supported_anatomy_subjects
    from healthvideo.workflows import repair_service, storyboard_parts

    layout = resolve_project_layout(project_dir)
    revision = layout.artifact_root
    try:
        validation = read_yaml(revision / _PARTS_VALIDATION_ARTIFACT)
        failure = incidents.incident_from_data(validation["incident"])
    except (FileNotFoundError, KeyError, TypeError, yaml.YAMLError):
        return None
    if failure.revision != layout.manifest.active_revision or failure.klass != "deterministic_data":
        return None

    scenes: list[str] = []
    errors: dict[str, list[str]] = {}
    for scene in storyboard_parts.incident_scenes(failure):
        if not _SCENE_TARGET_RE.fullmatch(scene):
            continue
        try:
            part = read_yaml(revision / "storyboard/parts" / f"{scene}.yaml")
        except (FileNotFoundError, TypeError, yaml.YAMLError):
            continue
        if part.get("status") == "invalid":
            scenes.append(scene)
            error = part.get("validation_error") or validation.get("error") or failure.message
            errors.setdefault(str(error), []).append(scene)
    if not scenes:
        return None

    brief = "\n".join([
        "Sửa các part phân cảnh lỗi trước khi chấm kịch bản.",
        *(f"- {', '.join(affected)} — {error}" for error, affected in errors.items()),
        "Subject giải phẫu được hỗ trợ — " + ", ".join(supported_anatomy_subjects()),
    ])
    target = incidents.Target(file=_PARTS_VALIDATION_ARTIFACT)
    failure = replace(failure, target=target, message=brief)
    if (not guidance_step_allowed(layout.manifest.state, "storyboard_design")
            or (revision / MEDICAL_APPROVAL_ARTIFACT).is_file()):
        return "blocked", failure
    plan = repair_service.Diagnosis(
        action="delegate", cause=str(validation.get("error") or failure.code),
        evidence=[_PARTS_VALIDATION_ARTIFACT], delegate_role="storyboard_director", brief=brief,
        target=target, scenes=scenes,
    )
    outcome, _ = repair_service._delegate_content_fix(
        root, slug, layout, plan, 0, source="auto-resolution", failure=failure, release_hold=False,
    )
    return ("rerouted" if outcome == "retry_requested" else "blocked"), failure


def _pre_dispatch_incident(
    root: Path,
    deps: RunDeps,
    entry: QueueEntry,
    project_dir: Path,
    step: str,
    fingerprint: str,
    *,
    allow_missing_storyboard: bool = False,
) -> tuple[incidents.Incident, tuple[str, ...], list[str]]:
    from healthvideo.workflows import shorts_plan
    from healthvideo.workflows.step_preflight import preflight_report

    rev_id = _active_revision_id(project_dir)
    validation = preflight_report(step, project_dir,
                                  allow_missing_storyboard=allow_missing_storyboard and step == "voice_prep")
    errors = list(validation.errors)
    missing: list[str] = list(errors)
    missing_paths = list(validation.missing_paths)
    if step == "shorts_plan" and (project_dir / "project.yaml").is_file():
        deps_missing = shorts_plan.missing_dependencies(project_dir)
        if MEDICAL_APPROVAL_ARTIFACT in deps_missing:
            outcome = _recover_presentation_drift_for_runner(root, project_dir, entry.slug)
            if outcome.get("status") == "needs_revise_product":
                return outcome["incident"], (), [str(outcome.get("reason") or "")]
            deps_missing = shorts_plan.missing_dependencies(project_dir)
        for dep in deps_missing:
            if dep not in missing:
                missing.append(dep)
                missing_paths.append(dep)
    if (
        step == "storyboard_design"
        and _missing_shorts_handoff(root, project_dir, entry, deps)
        and SHORTS_PLAN_ARTIFACT not in missing
    ):
        missing.append(SHORTS_PLAN_ARTIFACT)
        missing_paths.append(SHORTS_PLAN_ARTIFACT)

    prior_failed = _matching_failed_incident(root, entry.slug, rev_id, step, fingerprint)
    if (prior_failed is not None and step in {"script_review", "visual_review", "product_review"}
            and incidents.review_stage(prior_failed, exhausted=True) == step.removesuffix("_review")
            and (project_dir / "project.yaml").is_file()):
        revision = resolve_project_layout(project_dir).artifact_root
        if not decision.review_status(revision, step.removesuffix('_review'))["exhausted"]:
            prior_failed = None
    if (prior_failed is not None and step in {"revise_product", "revise_production"}
            and SHORTS_PLAN_ARTIFACT in f"{prior_failed.target.file} {prior_failed.message}"
            and deps.shorts_plan_ready(project_dir)):
        # The shorts owner already repaired the plan; this step's inputs did not change, so the
        # old failure would otherwise route back to shorts_producer forever (PYH-001 2026-12-12).
        prior_failed = None
    if prior_failed is not None:
        return prior_failed, tuple(missing), errors

    target: incidents.Target | None = None
    klass: incidents.Klass = "content_quality" if step in {"script_review", "visual_review", "product_review"} else "deterministic_data"
    code = ("dependency.expert_brief" if expert.EXPERT_BRIEF in missing_paths else
            "missing_inputs" if missing_paths else "agent.validation.preflight" if errors else "dispatch")
    message = "; ".join(missing)

    guidance = _active_leader_guidance(root, project_dir)
    if guidance and guidance.get("step") == step and guidance.get("source") != "doctor-review-retry":
        extracted = _guidance_target(guidance)
        if extracted is not None:
            if (guidance.get("source") == "repair-needs-asset"
                    or (extracted.file == "video/src/anatomy/library.json"
                        and step in {"storyboard_design", "revise_product"})):
                extracted = incidents.Target(file="storyboard/storyboard.yaml", scene=extracted.scene)
            target = extracted
            message = str(guidance.get("brief") or "").strip()

    if target is None and step in {"revise_product", "revise_production", "storyboard_design"}:
        prod_inc = production_retry.production_incident(root, entry.slug, project_dir=project_dir)
        if prod_inc is not None and prod_inc.target.file:
            target = prod_inc.target
            code = prod_inc.code
            klass = prod_inc.klass
            message = prod_inc.message

    if target is None and step == "revise_product" and (project_dir / "project.yaml").is_file():
        try:
            rev = resolve_project_layout(project_dir).artifact_root
            rounds = product_review._cycle(rev)
            if rounds and not rounds[-1].get("passed"):
                issues = rounds[-1].get("issues") or []
                unfixable = [item for item in issues if not item.get("fixable")]
                fixable = [item for item in issues if item.get("fixable")]
                if unfixable and not fixable:
                    first = unfixable[0]
                    scene = _SCENE_TARGET_RE.search(first.get("at", ""))
                    target = incidents.Target(file="storyboard/storyboard.yaml", scene=scene[0] if scene else None)
                    message = str(first.get("problem") or "")
                elif fixable:
                    for item in fixable:
                        for scope in item.get("edits") or ():
                            if isinstance(scope, Mapping) and scope.get("path"):
                                target = incidents.Target(file=str(scope["path"]))
                                break
                        if target is not None:
                            break
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            pass

    if target is None and step in {"revise_product", "revise_production"}:
        block = holds.block(root, entry.slug)
        if block:
            try:
                prior = incidents.read_blocked_incident(holds.path_for(root, entry.slug), rev_id)
                target = (prior.target if prior is not None else
                          incidents.legacy_incident(block["reason"]).guidance_target)
            except OSError:
                target = None

    incident = incidents.Incident(
        revision=rev_id,
        station=step,
        code=code,
        target=target or _step_default_target(step),
        input_hash=fingerprint,
        klass=klass,
        message=message,
        details={"missing": list(dict.fromkeys(missing_paths))} if missing_paths else None,
    )
    return incident, tuple(missing), errors


def _instructed_keep_script(
    root: Path,
    deps: RunDeps,
    entry: QueueEntry,
    project_dir: Path,
    pending_change: str | None,
) -> bool:
    texts = [
        pending_change or "",
        deps.reject_note(project_dir) or "",
        entry.doctor_note or "",
    ]
    guidance = _active_leader_guidance(root, project_dir)
    if guidance and guidance.get("step") in {"draft", "revise_medical"}:
        texts.append(str(guidance.get("brief") or ""))
    return any(_KEEP_SCRIPT_RE.search(item) for item in texts if item)


def _agent_timed_out(result: AgentResult) -> bool:
    return getattr(result, "timed_out", False)


def _failure_incident_from_result(
    project_dir: Path,
    step: str,
    fingerprint: str,
    result: AgentResult,
) -> incidents.Incident:
    from healthvideo.failures import (
        environment_remediation_hint,
        is_permission_or_env_denial,
    )

    rev_id = _active_revision_id(project_dir)
    kind = getattr(result, "failure_kind", None)
    log_excerpt = ""
    if result.log_path and result.log_path.is_file():
        try:
            log_excerpt = result.log_path.read_text(encoding="utf-8", errors="replace")[-2000:]
        except OSError:
            log_excerpt = ""
    message = f"agent {result.agent} thất bại ở bước {step}"
    details: dict[str, Any] | None = None
    if kind == "transient":
        klass: incidents.Klass = "transient"
        code = "timeout" if _agent_timed_out(result) else "agent.transient"
    elif kind == "configuration":
        klass = "code_defect"
        if log_excerpt and is_permission_or_env_denial(log_excerpt):
            code = "agent.environment_permission"
            hint = environment_remediation_hint(log_excerpt)
            snippet = " ".join(log_excerpt.strip().splitlines()[-3:])[:300]
            message = f"agent {result.agent} bị từ chối quyền/môi trường ở bước {step}: {hint} ({snippet})"
            details = {"failure_kind": "configuration", "remediation": hint}
        else:
            code = "agent.configuration"
    elif kind == "shared_code_violation":
        klass = "code_defect"
        code = "agent.shared_code_write"
    else:
        klass = "deterministic_data"
        code = "agent.submission_failed"
    return incidents.Incident(
        revision=rev_id,
        station=step,
        code=code,
        target=_step_default_target(step),
        input_hash=fingerprint,
        klass=klass,
        message=message,
        evidence=(str(result.log_path),) if result.log_path else (),
        details=details,
    )


def _capture_stat_ns(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_atime_ns, st.st_mtime_ns)


def _restore_file_if_changed(
    path: Path,
    raw: bytes,
    orig_times: tuple[int, int] | None,
) -> None:
    needs_write = True
    if path.is_file():
        try:
            if path.read_bytes() == raw:
                needs_write = False
        except OSError:
            needs_write = True
    if needs_write:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    if orig_times is not None:
        try:
            st = path.stat()
        except OSError:
            st = None
        if needs_write or st is None or st.st_mtime_ns != orig_times[1]:
            try:
                os.utime(path, ns=orig_times)
            except OSError:
                pass


def _run_agent_invocation(
    root: Path,
    deps: RunDeps,
    entry: QueueEntry,
    project_dir: Path,
    report: RunReport,
    *,
    step: str,
    brief_context: str,
    log_dir: Path,
    rewriting: bool = False,
    answering: bool = False,
    station07_edit: str | None = None,
    station07_storyboard: bool = False,
    defer_validation_record: bool = False,
    mark_blocked_on_failure: bool = True,
    allow_missing_storyboard: bool = False,
    review_correction: str = "",
) -> tuple[str, Path | None, str | None, dict[str, Any] | None]:
    """Run one agent step with incident decision, fingerprint retry gating, failover & quarantine."""
    from contextlib import ExitStack

    from healthvideo.workflows import decision as dispatch_policy
    from healthvideo.workflows import storyboard_parts

    revision = _active_revision_id(project_dir)
    if step == "shorts_plan" and project_distribution(project_dir) == TIKTOK_FULL_DISTRIBUTION:
        return "ok", None, None, None
    if step == "shorts_plan" and project_distribution(project_dir) == SERIES_DISTRIBUTION:
        try:
            save_estimated_series_plan(project_dir)
        except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
            failure = incidents.exception_incident(exc, revision=revision, station=step)
            reason = f"Không tính được kế hoạch bộ phần: {_sanitize_reason(exc)}"
            if mark_blocked_on_failure:
                _mark_blocked(root, entry.slug, reason, report, failure=failure, station=step)
            return "blocked", None, None, {"error": reason, "incident": failure}
        return "ok", None, None, None
    if loop := dispatch_policy.agent_loop_action(root, entry.slug, revision, step):
        exit_action = dispatch_policy.prepare_exit(root, entry.slug, loop)
        return "blocked", None, None, {"error": exit_action.reason, "incident": exit_action.incident}

    localized_storyboard_failure = False
    if step == "storyboard_design" and (project_dir / "project.yaml").is_file():
        parts_root = resolve_project_layout(project_dir).artifact_root
        medical_locked = (parts_root / MEDICAL_APPROVAL_ARTIFACT).is_file()
        parts_enabled = not medical_locked and storyboard_parts.enabled(parts_root)
        if parts_enabled:
            storyboard_parts.apply_rework(parts_root)
        if (parts_root / "storyboard/storyboard.yaml").is_file() and (medical_locked or parts_enabled):
            failure = storyboard_failure(project_dir)
            affected_scenes = storyboard_parts.incident_scenes(failure) if failure is not None else []
            if failure is not None and affected_scenes:
                if medical_locked:
                    auto_resolution.auto_resolve(root, entry.slug, failure)
                    return "blocked", None, None, {"incident": failure}
                localized_storyboard_failure = storyboard_parts.invalidate_scene(parts_root, failure)
        if parts_enabled:
            statuses = storyboard_parts.part_status(parts_root)
            if statuses and all(st == "ok" for st in statuses.values()) and (
                (parts_root / "storyboard/parts-validation.yaml").is_file()
                or ((parts_root / "storyboard/storyboard.yaml").is_file()
                    and storyboard_failure(project_dir) is not None)
            ):
                storyboard_parts.assemble(parts_root)
                if any(st == "invalid" for st in storyboard_parts.part_status(parts_root).values()):
                    localized_storyboard_failure = True

    guidance = _active_leader_guidance(root, project_dir)
    owner_role = deps.company.scope_role_for_step(step)
    storyboard_only_product = False
    if step == "revise_product":
        storyboard_only_product = _storyboard_only_product_guidance(guidance)
        if (guidance and guidance.get("step") == step and guidance.get("role") == "storyboard_director"
                and "storyboard_director" in deps.company.roles):
            owner_role = deps.company.roles["storyboard_director"]
    is_fixer = localized_storyboard_failure or _is_fixer_turn(
        root, project_dir, step, rewriting=rewriting, answering=answering, guidance=guidance,
    )
    if ((step == "draft" and station07_edit) or station07_storyboard
            or (step == "storyboard_design" and _is_parts_validation_guidance(guidance))):
        is_fixer = False
    conference_guide = guidance if (
        not station07_storyboard
        and guidance and guidance.get('source') == 'case_conference' and guidance.get('step') == step
    ) else None
    if conference_guide:
        owner_role = deps.company.roles[conference_guide['role']]
        is_fixer = False
    exec_role = (
        deps.company.fixer_role()
        if is_fixer and FIXER_ROLE in deps.company.roles
        else owner_role
    )
    from healthvideo.workflows.external_revision import is_external

    external_root, _ = _revision_root_or_error(project_dir)
    external_note = (
        '\nHồ sơ này là bản dựng ngoài (external): không có storyboard/Remotion. '
        'Chỉ chấm lời nhập cùng evidence/ledger.yaml hoặc video/clip/posts nhập và QA ffprobe. '
        'Không viết lại lời, nguồn, video hay tạo storyboard. Không tự nhận đã nghe/xem nếu chưa kiểm. '
        'Giữ nguyên schema báo cáo critic, chấm theo bằng chứng thực tế; thiếu dữ liệu thì ghi vấn đề.'
        if external_root is not None and is_external(external_root)
        else ''
    )

    def _build_turn_prompt(
        visual_batch: visual_review.InspectionBatch | None = None,
    ) -> str:
        built = _build_step_prompt(
            root, deps, entry, project_dir, step,
            rewriting=rewriting, answering=answering, role=owner_role, use_fixer=is_fixer,
            visual_batch=visual_batch,
        )
        if review_correction:
            body, heading, rules = built.rpartition("## Quy tắc cứng")
            built = (
                f"{body.rstrip()}\n\n{review_correction}\n\n{heading}{rules}"
                if heading else f"{built.rstrip()}\n\n{review_correction}"
            )
        if external_note:
            built += external_note
        return built

    prompt = _build_turn_prompt()
    if review_correction:
        # The correction is an instruction, not a change to the reviewed inputs.
        brief_context = brief_context.removesuffix('\n\n' + review_correction)
    fingerprint = agent_fingerprint(root, project_dir, step, brief_context)
    pre_incident, missing_inputs, preflight_errors = _pre_dispatch_incident(
        root,
        deps,
        entry,
        project_dir,
        step,
        fingerprint,
        allow_missing_storyboard=allow_missing_storyboard,
    )
    writable_fn = _step_writable_checker(root, project_dir, step, owner_role.id)

    with ExitStack() as claim_stack:
        claimed = claim_stack.enter_context(
            incidents.claim_incident(root, entry.slug, pre_incident.key())
        )
        if not claimed:
            reason = f"bước {step} đang được tiến trình khác giữ khóa"
            return "waiting", None, None, {"reason": reason}
        if is_project_paused(root, entry.slug):
            return "paused", None, None, None
        if app_update.update_pending(root):
            return "waiting", None, None, {"reason": f"bước {step} đang chờ cập nhật app."}
        now = production_retry._now()
        with _topic_lock(entry.slug):
            status = _agent_retry_status(root, project_dir, step, brief_context, fingerprint)
        interrupted = ((status.get("incident") or {}).get("details") or {}).get("agent_interrupted")
        if interrupted and status.get("kind") == "transient" and not status["allowed"]:
            if status["retry_after"]:
                return "waiting", None, None, {"reason": status["reason"]}
            failure = incidents.incident_from_data(status["incident"])
            return "blocked", None, None, {"error": status["reason"], "incident": failure}
        if not status["allowed"] or status.get("kind") is not None:
            preview = incidents.preview_decision(
                root,
                entry.slug,
                pre_incident,
                role=owner_role.id,
                writable=writable_fn,
                missing_inputs=missing_inputs,
                now=now,
                dispatch=True,
            )
            if preview.action == "run":
                has_release = (
                    incidents.attempt_release_pending(root, entry.slug, pre_incident)
                    or incidents.station_ticket_retry_pending(root, entry.slug, pre_incident.revision, step)
                )
                if not status["allowed"] and not has_release:
                    if status["retry_after"]:
                        return "waiting", None, None, {"reason": status["reason"]}
                    blocked_reason = f"bước {step}: cần sửa đầu vào hoặc cấu hình; {status['reason']}"
                    failure = incidents.incident_from_data(status["incident"]) if "incident" in status else pre_incident
                    if mark_blocked_on_failure:
                        _mark_blocked(root, entry.slug, blocked_reason, report, failure=failure)
                    return "blocked", None, None, {"error": blocked_reason, "incident": failure}
                if has_release and status.get("kind") is not None and not interrupted:
                    with _topic_lock(entry.slug):
                        clear_agent_retry(root, entry.slug, step)
        decision = incidents.dispatch_decide(
            root,
            entry.slug,
            pre_incident,
            role=owner_role.id,
            writable=writable_fn,
            missing_inputs=missing_inputs,
            now=now,
            defer_release=True,
        )
        if decision.action != "run":
            if decision.action == "wait_dependency":
                _record_outcome(report, entry.slug, "waiting_dependency")
                items = preflight_errors or list(decision.missing)
                reason = f"Đầu vào bước {step}:\n" + "\n".join(f"- {item}" for item in items)
                failure = pre_incident
                if mark_blocked_on_failure:
                    _mark_blocked(root, entry.slug, reason, report, failure=failure)
                return "blocked", None, None, {
                    "error": reason,
                    "agent_outcome": "waiting_dependency",
                    "decision": decision,
                    "incident": failure,
                }
            if decision.action == "route_to_owner":
                _record_outcome(report, entry.slug, "returned_out_of_scope")
                reason = (
                    f"bước {step} ngoài quyền sửa ({owner_role.id}); "
                    f"{decision.reason} -> {decision.owner_role}"
                )
                failure = pre_incident
                if (pre_incident.code == "dispatch" and owner_role.id == "editor"
                        and decision.owner_role == "storyboard_director"):
                    failure = replace(pre_incident, code="scope.storyboard_owner",
                                      klass="deterministic_data", message=reason)
                if mark_blocked_on_failure:
                    _mark_blocked(root, entry.slug, reason, report, failure=failure)
                return "blocked", None, None, {
                    "error": reason,
                    "agent_outcome": "returned_out_of_scope",
                    "decision": decision,
                    "incident": failure,
                }
            if decision.action == "ticket":
                out_of_scope = not writable_fn(pre_incident.target)
                agent_outcome: AgentOutcome = (
                    "returned_out_of_scope" if out_of_scope else "submission_rejected"
                )
                _record_outcome(report, entry.slug, agent_outcome)
                cause = pre_incident.message or decision.reason
                files = (pre_incident.target.file,) if pre_incident.target.file else ()
                if _is_needs_asset_failure(project_dir, pre_incident):
                    reason = f"bước {step} lỗi: {cause}"
                else:
                    incidents.open_ticket(root, entry.slug, pre_incident, cause=cause, files=files)
                    reason = f"Chờ dev lead sửa code: {cause}"
                if mark_blocked_on_failure:
                    _mark_blocked(root, entry.slug, reason, report, failure=pre_incident)
                return "blocked", None, None, {
                    "error": reason,
                    "agent_outcome": agent_outcome,
                    "decision": decision,
                    "incident": pre_incident,
                }
            if decision.action == "ask_doctor":
                _record_outcome(report, entry.slug, "returned_out_of_scope")
                reason = f"bước {step}: {decision.reason}"
                if mark_blocked_on_failure:
                    _mark_blocked(root, entry.slug, reason, report, failure=pre_incident)
                return "blocked", None, None, {
                    "error": reason,
                    "agent_outcome": "returned_out_of_scope",
                    "decision": decision,
                    "incident": pre_incident,
                }
            if decision.action == "skip_no_change":
                detail = pre_incident.message
                if not detail:
                    with _topic_lock(entry.slug):
                        detail = str(
                            _agent_retry_status(root, project_dir, step, brief_context, fingerprint).get("reason") or ""
                        )
                reason = (
                    f"bước {step}: {decision.reason} ({detail})"
                    if detail
                    else f"bước {step}: {decision.reason}"
                )
            elif decision.retry_at is not None:
                reason = f"bước {step}: đang chờ thử lại lúc {decision.retry_at.isoformat()}"
                return "waiting", None, None, {"reason": reason}
            else:
                reason = f"bước {step}: {decision.reason}"
            if mark_blocked_on_failure:
                _mark_blocked(root, entry.slug, reason, report, failure=pre_incident)
            return "blocked", None, None, {"error": reason, "decision": decision, "incident": pre_incident}

        before = deps.code_snapshot(root) if deps.code_snapshot is not None else None
        reviewing = step in {"script_review", "product_review"}
        guidance = _active_leader_guidance(root, project_dir)
        pending_review = (
            guidance if guidance and guidance.get("source") == "doctor-review-retry"
            and guidance.get("step") == step else None
        )
        reviewed_hash = (
            script_hash(project_dir)
            if step == "script_review"
            else product_review.render_hash(project_dir)
            if reviewing
            else ""
        )
        if reviewing and not review_correction and not pending_review and (project_dir / "project.yaml").is_file():
            protocol = script_review if step == "script_review" else product_review
            reused = protocol.reusable_review(project_dir)
            if reused is not None:
                _record_outcome(report, entry.slug, "submitted")
                return "ok", None, reviewed_hash, {
                    "fingerprint": fingerprint,
                    "pre_incident": pre_incident,
                    "reused_review": reused,
                    "agent_outcome": "submitted",
                }
        if step == "product_review" and (project_dir / "project.yaml").is_file():
            allow_rereview = bool(review_correction or pending_review)
            blocked = product_review.dispatch_review_block_reason(
                project_dir, allow_rereview=allow_rereview,
            )
            if blocked:
                unchanged = product_review.unchanged_review_incident(project_dir, allow_rereview=allow_rereview)
                if unchanged is not None and unchanged.message == blocked:
                    # FX.19: an unchanged product is a factory fault with an owner, not a review round.
                    if mark_blocked_on_failure:
                        _mark_blocked(root, entry.slug, blocked, report, failure=unchanged, station=step)
                    return "blocked", None, None, {"error": blocked, "incident": unchanged}
                if mark_blocked_on_failure:
                    _mark_blocked(root, entry.slug, blocked, report)
                return "blocked", None, None, {"error": blocked}
        critic_step = step in _CRITIC_STEPS
        budget_root: Path | None = None
        budget_event: str | None = None
        budget_stage = step.removesuffix('_review')
        missing_review = ""
        report_path: Path | None = None
        preserve_review = False
        untouched_prior_review = False
        prior_review_bytes: bytes | None = None
        prior_review_sig: tuple[int, int, int] | None = None
        prior_review_times: tuple[int, int] | None = None
        invoke_kwargs: dict[str, object] = {}
        checkpoint: dict[Path, bytes] = {}
        remaining_asset_scenes: list[str] | None = None
        asset_repair_changed = False
        restore_repair: Callable[[], None] | None = None
        parts_root = (resolve_project_layout(project_dir).artifact_root
                      if step == 'storyboard_design' and (project_dir / 'project.yaml').is_file() else None)
        granular = parts_root is not None and storyboard_parts.enabled(parts_root)
        parts_before = storyboard_parts.part_status(parts_root) if granular else {}
        before_ok_parts = {scene_id for scene_id, st in parts_before.items() if st == 'ok'}
        locked_parts = {parts_root / f'storyboard/parts/{scene_id}.yaml':
                        (parts_root / f'storyboard/parts/{scene_id}.yaml').read_bytes()
                        for scene_id, st in parts_before.items() if st == 'ok'}
        final_path = parts_root / 'storyboard/storyboard.yaml' if granular else None
        final_before = final_path.read_bytes() if final_path is not None and final_path.is_file() else None
        parts_errors: list[str] = []
        locked_edits: set[str] = set()

        agent_returned = False

        def invoke_agent(*args, **kwargs):
            nonlocal agent_returned
            try:
                try:
                    invoked = deps.invoke(*args, **kwargs)
                except incidents.ValidationIncidentError:
                    if not agent_returned:
                        incidents.record_agent_result(root, entry.slug, pre_incident, now)
                        agent_returned = True
                    raise
                if not agent_returned:
                    try:
                        has_log_output = bool(invoked.log_path and invoked.log_path.stat().st_size)
                    except OSError:
                        has_log_output = False
                    if invoked.ok or (has_log_output and not _agent_timed_out(invoked)
                                      and invoked.failure_kind != "cancelled"):
                        incidents.record_agent_result(root, entry.slug, pre_incident, now)
                        agent_returned = True
                return invoked
            finally:
                for path, raw in locked_parts.items():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    if not path.is_file() or path.read_bytes() != raw:
                        locked_edits.add(path.stem)
                        path.write_bytes(raw)
                # In parts mode Python alone promotes the final, even if an agent follows
                # an obsolete submit instruction or stops after writing a partial board.
                if final_path is not None:
                    if final_before is None:
                        final_path.unlink(missing_ok=True)
                    else:
                        final_path.parent.mkdir(parents=True, exist_ok=True)
                        final_path.write_bytes(final_before)

        def part_artifact(path: Path) -> bool:
            return bool(granular and (path.is_relative_to(parts_root / 'storyboard/parts')
                                      or path in {parts_root / storyboard_parts.METADATA,
                                                  parts_root / storyboard_parts.CHECKPOINT_FILE,
                                                  parts_root / 'storyboard/parts-validation.yaml'}))

        scope_rejected = False
        scoped_product = False
        product_finalized = False
        fix_targets_before: dict[str, str] | None = None
        fix_targets_after: dict[str, str] | None = None
        try:
            scoped_storyboard = (step == 'storyboard_design' and (project_dir / 'project.yaml').is_file()
                                 and (resolve_project_layout(project_dir).artifact_root
                                      / 'reviews/storyboard-rework.yaml').is_file())
            scoped_script = step == 'draft' and rewriting and not answering
            whole_draft_rework = scoped_script and change_request.whole_script_requested(
                project_dir, change_request.pending_note(project_dir) or '',
            )
            scoped_script = scoped_script and not whole_draft_rework
            scoped_product = step == 'revise_product' and (project_dir / 'project.yaml').is_file()
            scoped_medical = (step == 'revise_medical' or whole_draft_rework) and (
                project_dir / 'project.yaml'
            ).is_file()
            if step == 'revise_medical' and (project_dir / 'project.yaml').is_file():
                change_request.ensure_pending_script_review_credit(project_dir)
            scoped = scoped_script or scoped_product or scoped_medical or scoped_storyboard or station07_storyboard
            repair_root = resolve_project_layout(project_dir).artifact_root if scoped else project_dir
            if scoped_product:
                from healthvideo.workflows.repair_service import (
                    existing_asset_assignment,
                )

                claim_stack.enter_context(product_review.product_state_checkpoint(repair_root))
                asset_assignment = existing_asset_assignment(root, entry.slug, guidance)
                rendered_visuals = _rendered_scene_visuals(repair_root) if asset_assignment is not None else {}
                product_guidance_brief = str(guidance.get('brief') or '') if (
                    guidance and guidance.get('step') == 'revise_product'
                ) else ''
                if owner_role.id == 'storyboard_director' or storyboard_only_product:
                    assigned_product_scenes, _ = _allowed_revise_product_scope(root, project_dir)
            # Keep a full textual checkpoint so an invalid agent save/state transition is reversible.
            checkpoint = {}
            checkpoint_times: dict[Path, tuple[int, int]] = {}
            if scoped:
                checkpoint_paths = [
                    p for p in repair_root.rglob('*.yaml')
                    if p.is_file() and not part_artifact(p)
                ]
                manifest_file = project_dir / 'project.yaml'
                if manifest_file not in checkpoint_paths:
                    checkpoint_paths.append(manifest_file)
                for p in checkpoint_paths:
                    st = _capture_stat_ns(p)
                    checkpoint[p] = p.read_bytes()
                    if st is not None:
                        checkpoint_times[p] = st
            storyboard_before = (read_yaml(repair_root / 'reviews/storyboard-rework.yaml')
                                 if scoped_storyboard else None)
            product_before = product_review.repair_files(project_dir) if scoped_product else {}
            storyboard_changed = False
            product_before_times: dict[str, tuple[int, int]] = {}
            if scoped_product:
                product_review.save_repair_checkpoint(project_dir, product_before)
                repo = project_dir.parent.parent
                for relative in product_before:
                    target = repo / relative
                    st = checkpoint_times.get(target)
                    if st is None:
                        st = _capture_stat_ns(target)
                    if st is not None:
                        product_before_times[relative] = st
            protected_dirs = (('script', 'storyboard', 'assets', 'evidence', 'explainer', 'posts', 'reviews')
                              if scoped else ())
            protected_before = {p for name in protected_dirs for p in (repair_root / name).rglob('*.yaml')}
            protected_before = {p for p in protected_before if not part_artifact(p)}
            # Voice preparation owns this sibling artifact and may save it concurrently.
            sibling_files: set[Path] = set()
            if scoped_storyboard:
                sibling_files.add(repair_root / 'script/voice-prep.yaml')
            if scoped_product:
                sibling_files.add(repair_root / product_review.REPAIR_CHECKPOINT)
                sibling_files.add(repair_root / product_review.PRESENTATION_BASELINES)
            protected_before -= sibling_files
            for sibling in sibling_files:
                checkpoint.pop(sibling, None)
                checkpoint_times.pop(sibling, None)
            newline_targets: set[Path] = set()
            board_path = repair_root / 'storyboard/storyboard.yaml'
            if station07_storyboard:
                newline_targets.add(board_path)
            elif scoped_script:
                newline_targets.add(script_review.script_path(project_dir))
            elif scoped_product:
                if conference_guide:
                    repo = project_dir.parent.parent
                    newline_targets.update(repo / path for path in conference_guide['edits'])
                    if conference_guide['scenes']:
                        newline_targets.add(board_path)
                    if conference_guide.get('illustration_scenes'):
                        newline_targets.add(repair_root / 'assets/asset-manifest.yaml')
                elif owner_role.id == 'storyboard_director' or storyboard_only_product:
                    newline_targets.add(board_path)
                else:
                    newline_targets.update(repair_root / rel for rel in product_review._EDITABLE_REV_YAMLS)
            elif scoped_storyboard or scoped_medical:
                scope_plan = storyboard_before
                if scoped_medical:
                    plan_bytes = checkpoint.get(repair_root / rework.PLAN)
                    scope_plan = yaml.safe_load(plan_bytes) if plan_bytes else None
                if scope_plan:
                    newline_targets.update(repair_root / rel for rel, ids in scope_plan['scope'].items() if ids)
            newline_originals: dict[Path, tuple[bytes, tuple[int, int] | None]] = {}
            product_repo = project_dir.parent.parent
            for target in newline_targets:
                if target in checkpoint:
                    newline_originals[target] = (checkpoint[target], checkpoint_times.get(target))
                elif scoped_product and target.is_relative_to(product_repo):
                    rel = target.relative_to(product_repo).as_posix()
                    if rel in product_before:
                        newline_originals[target] = (product_before[rel], product_before_times.get(rel))
            if (is_fixer or step == "revise_product" or scoped_script
                    or scoped_product or scoped_medical or scoped_storyboard):
                fix_targets_before = _snapshot_fix_targets(
                    project_dir, step, product_before=product_before,
                )

            changes_dir = repair_root / 'reviews/changes'

            def restore_repair() -> None:
                repo = project_dir.parent.parent
                rev_resolved = repair_root.resolve()
                current_paths = {p for name in protected_dirs for p in (repair_root / name).rglob('*.yaml')
                                 if not part_artifact(p) and not p.is_relative_to(changes_dir)}
                for path in current_paths - protected_before - sibling_files:
                    if _is_shared_code_path(path, repo):
                        continue
                    path.unlink(missing_ok=True)
                for path, raw in checkpoint.items():
                    if path.is_relative_to(changes_dir) or _is_shared_code_path(path, repo):
                        continue
                    _restore_file_if_changed(path, raw, checkpoint_times.get(path))
                if scoped_product:
                    for relative in product_review.repair_files(project_dir).keys() - product_before.keys():
                        target = (repo / relative).resolve()
                        if target.is_relative_to(rev_resolved) and not _is_shared_code_path(target, repo):
                            target.unlink(missing_ok=True)
                    for relative, raw in product_before.items():
                        target = (repo / relative).resolve()
                        if target.is_relative_to(rev_resolved) and not _is_shared_code_path(target, repo):
                            _restore_file_if_changed(
                                target, raw, product_before_times.get(relative)
                            )
            slots = deps.company.chain(
                exec_role.id,
                rework=False if exec_role.id == FIXER_ROLE else (
                    scoped_script or scoped_medical or scoped_product or scoped_storyboard
                ),
            )
            # Retry status is already scoped by the input fingerprint (including revision).
            # Preserve its allow/block decision; escalation never resets a retry hold.
            if exec_role.tier == 'medium' and exec_role.models is None and status.get('consecutive_failures', 0) >= 2:
                slots = list(deps.company.tiers['hard'])
            visual_batches: list[visual_review.InspectionBatch] = []
            visual_index_data: dict[str, Any] | None = None
            visual_index_sha: str | None = None
            if critic_step:
                if step == 'script_review' and (project_dir / 'project.yaml').is_file():
                    handoff = _handoff_invalid_storyboard_parts(root, project_dir, entry.slug)
                    if handoff is not None:
                        outcome, failure = handoff
                        return outcome, None, None, {"error": failure.message, "incident": failure}
                excluded = _maker_slots_for_critic(root, entry.slug, exec_role.id, company=deps.company)
                identities = {slot.model_identity for slot in excluded}
                slots = tuple(slot for slot in slots if slot.model_identity not in identities)
                if not slots:
                    raise ValueError('No independent critic model remains after excluding maker models; stopped.')
                if excluded and _invoke_supports_exclude(deps.invoke):
                    invoke_kwargs['exclude_slots'] = excluded
                revision = (
                    resolve_project_layout(project_dir).artifact_root
                    if (project_dir / "project.yaml").is_file()
                    else project_dir
                )
                report_path = revision / f'reviews/{step.replace("_", "-")}.yaml'
                if step == 'visual_review' and (project_dir / "project.yaml").is_file():
                    visual_index_path = revision / visual_review.CANDIDATES
                    if visual_index_path.is_file():
                        visual_index_data = read_yaml(visual_index_path)
                        visual_index_sha = sha256_file(visual_index_path)
                        visual_batches = visual_review.plan_inspection_batches(revision, visual_index_data)
                if step == 'script_review':
                    _quarantine_review(project_dir, step, log_dir)
                else:
                    preserve_review = True
                    report_path, prior_review_bytes, prior_review_sig, prior_review_times = _snapshot_review_file(
                        revision, step, log_dir,
                    )
                if review_budget.enabled(revision):
                    quota = QuotaBook(root / QUOTA_FILE)
                    now = datetime.now().astimezone()
                    if all(quota.resting(slot, now) for slot in slots):
                        raise AllAgentsExhausted(quota.earliest_return(slots, now))
                    budget_root = revision
                    budget_event = uuid4().hex
                    review_budget.consume_review_budget(revision, budget_stage, budget_event)

            batched_visual_review = (
                len(visual_batches) > 1
                and visual_index_data is not None
                and report_path is not None
            )
            batched_report_written = False
            batch_detail_prefix = ""

            def _raise_if_slots_exhausted(invoked_result: AgentResult) -> None:
                quota_exhausted = getattr(invoked_result, "quota_exhausted", False)
                if not invoked_result.ok and (
                    quota_exhausted
                    or invoked_result.failure_kind in {'configuration', 'model_unavailable'}
                ):
                    now_utc = datetime.now(UTC)
                    quota_book = QuotaBook(root / QUOTA_FILE)
                    if (
                        quota_exhausted
                        or invoked_result.failure_kind == 'model_unavailable'
                        or all(quota_book.resting(slot, now_utc) for slot in slots)
                    ):
                        back = quota_book.earliest_return(slots, now_utc)
                        if back is None:
                            back = now_utc + (DEFAULT_REST if quota_exhausted else BUSY_REST)
                        raise AllAgentsExhausted(back)

            def _restore_review_artifact() -> None:
                if not preserve_review or report_path is None:
                    return
                if prior_review_bytes is not None:
                    _restore_file_if_changed(report_path, prior_review_bytes, prior_review_times)
                elif batched_visual_review:
                    report_path.unlink(missing_ok=True)

            try:
                if batched_visual_review:
                    assert visual_index_data is not None and report_path is not None
                    batch_reports: list[dict[str, Any]] = []
                    completed_batches: list[visual_review.InspectionBatch] = []
                    stopped_for_safety = False
                    result = AgentResult(slots[0].cli, False, False, log_dir / "visual-review-batch.log")
                    for batch in visual_batches:
                        if batch.index > 1 and is_project_paused(root, entry.slug):
                            result = replace(result, ok=False, failure_kind='cancelled')
                            break
                        report_path.unlink(missing_ok=True)
                        batch_prompt = _build_turn_prompt(visual_batch=batch)
                        result = invoke_agent(
                            slots,
                            batch_prompt,
                            cwd=root,
                            log_dir=log_dir,
                            role=exec_role.id,
                            slug=entry.slug,
                            step=step,
                            **invoke_kwargs,
                        )
                        _raise_if_slots_exhausted(result)
                        if not result.ok or is_project_paused(root, entry.slug):
                            if is_project_paused(root, entry.slug):
                                result = replace(result, ok=False, failure_kind='cancelled')
                            break
                        if not report_path.is_file():
                            missing_review = (
                                f"Agent không ghi báo cáo mới cho lô {batch.index}/{batch.total} "
                                f"tại reviews/{step.replace('_', '-')}.yaml"
                            )
                            result = replace(result, ok=False, failure_kind='transient')
                            break
                        try:
                            batch_report = read_agent_yaml(report_path)
                        except AgentEncodingError as error:
                            raise incidents.encoding_error(step, visual_review.REPORT, error) from error
                        validated_batch = visual_review.validate_batch_report(
                            revision,
                            visual_index_data,
                            batch,
                            batch_report,
                            expected_index_sha=visual_index_sha,
                        )
                        batch_archive = (
                            log_dir
                            / "review-artifacts"
                            / f"visual_review-batch-{batch.index:02d}-of-{batch.total:02d}-{uuid4().hex[:8]}.yaml"
                        )
                        batch_archive.parent.mkdir(parents=True, exist_ok=True)
                        batch_archive.write_bytes(report_path.read_bytes())
                        batch_reports.append(validated_batch)
                        completed_batches.append(batch)
                        if visual_review.report_has_blocking_safety(validated_batch):
                            stopped_for_safety = True
                            break
                    if result.ok and not is_project_paused(root, entry.slug):
                        merged_report = visual_review.merge_batch_reports(
                            revision,
                            visual_index_data,
                            completed_batches,
                            batch_reports,
                            expected_index_sha=visual_index_sha,
                            allow_early_safety_stop=stopped_for_safety,
                        )
                        write_yaml_atomic(report_path, merged_report)
                        batched_report_written = True
                        batch_detail_prefix = f"batches={len(completed_batches)}/{len(visual_batches)}; "
                else:
                    result = invoke_agent(
                        slots,
                        prompt,
                        cwd=root,
                        log_dir=log_dir,
                        role=exec_role.id,
                        slug=entry.slug,
                        step=step,
                        **invoke_kwargs,
                    )
                    _raise_if_slots_exhausted(result)
            except AllAgentsExhausted:
                _restore_review_artifact()
                if budget_root is not None and budget_event is not None:
                    # This reservation never reached a provider. Preserve all other ledger entries.
                    with revision_lock(budget_root / "reviews/budget"):
                        ledger = review_budget._read(budget_root)
                        events = ledger["stages"][budget_stage]
                        events[:] = [event for event in events if event["event_id"] != budget_event]
                        write_yaml_atomic(budget_root / review_budget.LEDGER, ledger)
                raise
            except BaseException as exc:
                _restore_review_artifact()
                if budget_root is not None and budget_event is not None:
                    review_budget.finish_attempt(budget_root, budget_stage, budget_event,
                                                 outcome='failed', detail=_sanitize_reason(exc))
                raise
            if preserve_review:
                if not result.ok or is_project_paused(root, entry.slug):
                    _restore_review_artifact()
                elif not batched_report_written and report_path is not None and _review_file_untouched(
                    report_path, prior_review_bytes, prior_review_sig,
                ):
                    if prior_review_bytes is not None and not report_path.is_file():
                        _restore_file_if_changed(report_path, prior_review_bytes, prior_review_times)
                    if budget_event is not None or (step == 'visual_review' and prior_review_bytes is not None):
                        missing_review = f"Agent không ghi báo cáo mới tại reviews/{step.replace('_', '-')}.yaml"
                        result = replace(result, ok=False, failure_kind='transient')
                    elif step == 'product_review':
                        untouched_prior_review = True
            elif (budget_root is not None and budget_event is not None
                  and result.ok and report_path is not None and not report_path.is_file()):
                missing_review = f"Agent không ghi báo cáo mới tại reviews/{step.replace('_', '-')}.yaml"
                result = replace(result, ok=False, failure_kind='transient')
            if budget_root is not None and budget_event is not None:
                attempt_detail = (
                    f'{missing_review}; {result.log_path}'
                    if missing_review
                    else f'{batch_detail_prefix}{result.log_path}'
                )
                review_budget.finish_attempt(
                    budget_root, budget_stage, budget_event,
                    outcome='reported' if result.ok else 'failed',
                    detail=attempt_detail,
                    report=report_path if result.ok else None)
            if pending_review and not missing_review:
                from healthvideo.workflows.repair_service import _doctor_release

                if _doctor_release(
                    root, entry.slug, resolve_project_layout(project_dir), pending_review["question_id"],
                    pending_review["blocked_detail"],
                ):
                    _leader_guidance_path(root, entry.slug).unlink(missing_ok=True)

            if granular and result.ok:
                parts_errors = storyboard_parts.assemble(parts_root)

            for correction in range(2):
                if not scoped:
                    if result.ok:
                        _validate_agent_step_files(project_dir, step)
                    break
                try:
                    if result.ok:
                        for path, (original, orig_times) in newline_originals.items():
                            if path.is_file():
                                raw = path.read_bytes()
                                normalized = scoped_review.restore_line_endings(original, raw)
                                if normalized != raw:
                                    timestamps = orig_times if normalized == original else None
                                    _restore_file_if_changed(path, normalized, timestamps)
                        _validate_agent_step_files(project_dir, step)
                    protected_after = {p for name in protected_dirs
                                       for p in (repair_root / name).rglob('*.yaml')
                                       if not part_artifact(p)} - sibling_files
                    extra_allowed = ({repair_root / 'script/questions.yaml'} if scoped_medical
                                     and deps.read_state(project_dir) == WorkflowState.RESEARCH_IN_PROGRESS
                                     else set())
                    if scoped_medical:
                        extra_allowed |= _authorized_medical_prepend_paths(repair_root, checkpoint)
                    if scoped_storyboard:
                        extra_allowed.add(repair_root / 'reviews/storyboard-rework.yaml')
                    if (protected_after - extra_allowed) != (protected_before - extra_allowed):
                        raise incidents.validation_error(step, 'scope.locked', _step_default_target(step), 'Repair scope violation: file creation/deletion')
                    for original, raw in checkpoint.items():
                        if (original.is_relative_to(repair_root / 'reviews') and original not in extra_allowed
                                and original.read_bytes() != raw):
                            raise incidents.validation_error(step, 'scope.locked', _step_default_target(step), f'Repair scope violation: review record is read-only: {original}')
                    if station07_storyboard:
                        for original, raw in checkpoint.items():
                            if (original != repair_root / 'storyboard/storyboard.yaml'
                                    and original.read_bytes() != raw):
                                raise ValueError(f'Repair scope violation: {original}')
                    elif scoped_script:
                        path = script_review.script_path(project_dir)
                        script_review.check_rewrite(project_dir, checkpoint[path], path.read_bytes())
                        if conference_guide:
                            from healthvideo.workflows.conference_run import (
                                check_script_assignment,
                            )

                            check_script_assignment(conference_guide, checkpoint[path], path.read_bytes())
                            if path.read_bytes() == checkpoint[path]:
                                raise ValueError('Việc giao qua hội chẩn chưa sửa dòng kịch bản.')
                            if (project_dir / 'project.yaml').read_bytes() != checkpoint[project_dir / 'project.yaml']:
                                raise ValueError('Việc giao qua hội chẩn chỉ được sửa dòng kịch bản.')
                        for original, raw in checkpoint.items():
                            if original != path and original.is_relative_to(repair_root) and (
                                original.parts[len(repair_root.parts)] in
                                {'script', 'storyboard', 'assets', 'evidence', 'explainer'}
                                | ({'posts'} if conference_guide else set())
                            ) and original.read_bytes() != raw:
                                raise incidents.validation_error(step, 'scope.locked', _step_default_target(step), f'Repair scope violation: {original}')
                    elif scoped_product:
                        if not result.ok:
                            restore_repair()
                            product_finalized = True
                            break
                        manifest_path = project_dir / 'project.yaml'
                        if manifest_path.read_bytes() != checkpoint[manifest_path]:
                            raise incidents.validation_error(step, 'scope.locked', _step_default_target(step), 'Repair scope violation: project manifest is read-only')
                        if conference_guide:
                            from healthvideo.workflows.conference_run import (
                                check_product_assignment,
                            )

                            board_key = (repair_root / 'storyboard/storyboard.yaml').relative_to(
                                project_dir.parent.parent,
                            ).as_posix()
                            check_product_assignment(
                                conference_guide, board_key, product_before, product_review.repair_files(project_dir),
                            )
                        elif owner_role.id == 'storyboard_director' or storyboard_only_product:
                            board_key = (repair_root / 'storyboard/storyboard.yaml').relative_to(
                                project_dir.parent.parent,
                            ).as_posix()
                            manifest_key = (repair_root / 'assets/asset-manifest.yaml').relative_to(
                                project_dir.parent.parent,
                            ).as_posix()
                            allowed_keys = (
                                {board_key, manifest_key} if assigned_product_scenes else {board_key}
                            )
                            product_after = product_review.repair_files(project_dir)
                            if any(product_after.get(key) != product_before.get(key)
                                   for key in (product_after.keys() | product_before.keys()) - allowed_keys):
                                raise incidents.validation_error(step, 'scope.locked', _step_default_target(step), 'Repair scope violation: only the assigned storyboard is writable')
                            if product_after.get(board_key) != product_before.get(board_key):
                                scoped_review.check_nodes(
                                    product_before[board_key], product_after[board_key],
                                    assigned_product_scenes, 'scenes',
                                )
                            if product_after.get(manifest_key) != product_before.get(manifest_key):
                                before_sb = (
                                    yaml.safe_load(product_before[board_key])
                                    if board_key in product_before else {}
                                )
                                after_sb = (
                                    yaml.safe_load(product_after[board_key])
                                    if board_key in product_after else {}
                                )
                                product_review._check_asset_manifest_repair(
                                    repair_root,
                                    product_before.get(manifest_key),
                                    product_after.get(manifest_key),
                                    before_sb,
                                    after_sb,
                                    assigned_product_scenes,
                                )
                        product_review.check_repair(project_dir, product_before, guidance_brief=product_guidance_brief)
                        board = repair_root / 'storyboard/storyboard.yaml'
                        board_changed = board.is_file() and (
                            board.read_bytes() != checkpoint.get(board)
                        )
                        manifest_file = repair_root / 'assets/asset-manifest.yaml'
                        manifest_changed = manifest_file.is_file() and (
                            manifest_file.read_bytes() != checkpoint.get(manifest_file)
                        )
                        storyboard_changed = board_changed or manifest_changed
                        if asset_assignment is not None:
                            assigned = asset_assignment[1]
                            before_visuals = _scene_visuals(checkpoint[board]) if board in checkpoint else {}
                            after_visuals = _scene_visuals(board.read_bytes()) if board_changed else before_visuals
                            # PYH-006 2026-12-12: count repairs since the reviewed render too.
                            asset_repair_changed = any(
                                scene in after_visuals and any(
                                    scene in baseline and baseline[scene] != after_visuals[scene]
                                    for baseline in (before_visuals, rendered_visuals)
                                )
                                for scene in assigned
                            )
                            if not asset_repair_changed:
                                remaining_asset_scenes = assigned
                                restore_repair()
                                storyboard_changed = False
                                product_finalized = True
                                break
                            storyboard_changed = True
                        # FX.19: changed scenes are re-checked with the part validator before
                        # the repair is accepted; a failure returns the turn with that error.
                        part_sync = (storyboard_parts.post_gate_sync(repair_root, checkpoint.get(board))
                                     if board_changed else {})
                        product_review.finalize_product_repair(
                            project_dir, product_before, guidance_brief=product_guidance_brief,
                        )
                        storyboard_parts.apply_post_gate_sync(repair_root, part_sync)
                        product_finalized = True
                    elif scoped_storyboard:
                        rework.check_storyboard(project_dir,
                                               {name: repair_root / name for name in storyboard_before['snapshot']},
                                               plan=storyboard_before)
                        for original, raw in checkpoint.items():
                            if original.is_relative_to(repair_root) and (
                                original.parts[len(repair_root.parts)] in {'script', 'evidence', 'explainer'}
                            ) and (original.relative_to(repair_root).as_posix() not in storyboard_before['snapshot']
                                   and original.read_bytes() != raw):
                                raise incidents.validation_error(step, 'scope.locked', _step_default_target(step), f'Repair scope violation: {original}')
                    else:
                        rework.check(project_dir)
                        for original, raw in checkpoint.items():
                            if original.is_relative_to(repair_root) and (
                                original.parts[len(repair_root.parts)] in {'evidence', 'explainer'}
                            ) and original.read_bytes() != raw:
                                raise incidents.validation_error(step, 'scope.locked', _step_default_target(step), f'Repair scope violation: {original}')
                    break
                except (ValueError, OSError) as scope_error:
                    scope_rejected = True
                    restore_repair()
                    write_text_atomic(log_dir / 'repair-scope-rejection.txt', str(scope_error))
                    if is_fixer or correction == 0:
                        fx_scenes, fx_issues = _extract_fix_context(
                            root, project_dir, step, extra_text=str(scope_error),
                        )
                        record_fix_attempt(
                            root,
                            entry.slug,
                            revision=_active_revision_id(project_dir),
                            step=step,
                            owner_role=owner_role.id,
                            scenes=fx_scenes,
                            issues=fx_issues,
                            outcome="rejected",
                            rejection=str(scope_error),
                        )
                    if (correction or not result.ok or station07_storyboard
                            or (guidance and guidance.get("step") == step
                                and guidance.get("validation_feedback"))):
                        raise
                    corr_role = deps.company.fixer_role() if FIXER_ROLE in deps.company.roles else exec_role
                    corr_slots = deps.company.chain(corr_role.id)
                    correction_prompt = _build_step_prompt(
                        root, deps, entry, project_dir, step,
                        rewriting=rewriting, answering=answering, role=owner_role, use_fixer=True,
                    )
                    if granular:
                        for scene_id, part_state in storyboard_parts.part_status(parts_root).items():
                            if part_state == 'ok':
                                path = parts_root / f'storyboard/parts/{scene_id}.yaml'
                                locked_parts[path] = path.read_bytes()
                    is_fixer = True
                    result = invoke_agent(
                        corr_slots,
                        correction_prompt + '\nĐầu ra bị trả lại: ' + str(scope_error)
                        + '\nĐã khôi phục checkpoint. Sửa lại đúng phạm vi một lần duy nhất.',
                        cwd=root, log_dir=log_dir, role=corr_role.id, slug=entry.slug, step=step,
                        **invoke_kwargs,
                    )
                    if granular and result.ok:
                        parts_errors = storyboard_parts.assemble(parts_root)
            if granular and scoped_storyboard and result.ok and not parts_errors:
                (parts_root / 'reviews/storyboard-rework.yaml').unlink(missing_ok=True)
            if fix_targets_before is not None:
                fix_targets_after = _snapshot_fix_targets(
                    project_dir, step, product_before=product_before,
                )
        except AllAgentsExhausted as exc:
            if checkpoint and restore_repair is not None:
                restore_repair()
            if preserve_review and prior_review_bytes is not None and report_path is not None:
                _restore_file_if_changed(report_path, prior_review_bytes, prior_review_times)
            back = exc.earliest_return or (datetime.now(UTC) + DEFAULT_REST)
            with _topic_lock(entry.slug):
                record_model_resume(root, project_dir, step, brief_context, until=back)
            _record_code_changes(root, entry.slug, deps, report, before, role=owner_role.id)
            with _REPORT_LOCK:
                if entry.slug not in report.waiting_model:
                    report.waiting_model.append(entry.slug)
            return "waiting_model", None, None, None
        except Exception as exc:  # noqa: BLE001 — a failed tool holds only this topic
            if checkpoint and restore_repair is not None:
                restore_repair()
            if preserve_review and prior_review_bytes is not None and report_path is not None:
                _restore_file_if_changed(report_path, prior_review_bytes, prior_review_times)
            if is_project_paused(root, entry.slug):
                return "paused", None, None, None
            if step == "revise_product" and isinstance(exc, product_review.PresentationContractRegressionError):
                from healthvideo.workflows import repair_service as repair_service_mod
                from healthvideo.workflows import (
                    storyboard_design as storyboard_design_mod,
                )

                rev_root = (
                    resolve_project_layout(project_dir).artifact_root
                    if (project_dir / "project.yaml").is_file()
                    else None
                )
                remaining_r5 = (
                    storyboard_design_mod.r5_presentation_incident(
                        rev_root, project_dir=project_dir, blocking_only=True,
                    )
                    if rev_root is not None
                    else None
                )
                if remaining_r5 is not None:
                    reroute_outcome = repair_service_mod.reroute_r5_presentation_after_revise_product(
                        root, entry.slug, project_dir, remaining_r5,
                    )
                    _record_code_changes(root, entry.slug, deps, report, before, role=owner_role.id)
                    if reroute_outcome == "retry_requested":
                        _mark_advanced(root, entry.slug, report)
                        return "presentation_rerouted", None, None, None
                    if reroute_outcome == "presentation_warning":
                        _leader_guidance_path(root, entry.slug).unlink(missing_ok=True)
                        _mark_advanced(root, entry.slug, report)
                        return "presentation_rerouted", None, None, None
                    blocked_reason = f"sau revise_product vẫn còn lỗi trình bày R5: {_sanitize_reason(exc)}"
                    _record_outcome(report, entry.slug, "returned_out_of_scope")
                    if mark_blocked_on_failure:
                        _mark_blocked(
                            root, entry.slug, blocked_reason, report,
                            failure=remaining_r5, station="produce",
                        )
                    return "blocked", None, None, {"error": blocked_reason, "incident": remaining_r5}
            fail_inc = incidents.exception_incident(
                exc, revision=_active_revision_id(project_dir), station=step, input_hash=fingerprint,
            )
            if step == "revise_product" and guidance and guidance.get("step") == step and (
                fail_inc.code == "scope.no_change" or _is_needs_asset_failure(project_dir, fail_inc)
            ):
                from healthvideo.workflows.gate_review import presentation_warning_only

                origin_key = (guidance.get("origin") or {}).get("incident_key", "")
                origin = incidents.incident_by_key(root, entry.slug, origin_key)
                if origin and presentation_warning_only(origin):
                    auto_resolution.release_presentation_warning(root, entry.slug, origin)
                    _leader_guidance_path(root, entry.slug).unlink(missing_ok=True)
                    _record_code_changes(root, entry.slug, deps, report, before, role=owner_role.id)
                    _mark_advanced(root, entry.slug, report)
                    return "presentation_rerouted", None, None, None
            if fail_inc.target == incidents.Target():
                fail_inc = replace(fail_inc, target=_step_default_target(step))
            kind = {"transient": "transient", "code_defect": "configuration"}.get(fail_inc.klass, "validation")
            observed_fp = agent_fingerprint(root, project_dir, step, brief_context)
            with _topic_lock(entry.slug):
                record_agent_failure(
                    root, project_dir, step, fingerprint, kind, exc, observed_fingerprint=observed_fp,
                    failure=fail_inc,
                )
            now = production_retry._now()
            incidents._record_attempt_at(root, entry.slug, fail_inc, "failed", now,
                                         consume_release=False)
            fail_decision = incidents.preview_decision(root, entry.slug, fail_inc, now=now)
            guided_scope_rejection = bool(
                scope_rejected
                and guidance is not None
                and guidance.get("step") == step
                and guidance.get("revision") == _active_revision_id(project_dir)
            )
            needs_asset_failure = _is_needs_asset_failure(
                project_dir, fail_inc,
            )
            asked_about_asset = False
            if fail_inc.klass in {"deterministic_data", "content_quality"} and guidance and guidance.get("step") == step:
                from healthvideo.workflows.repair_service import (
                    ask_after_existing_asset_repair,
                )

                asked_about_asset = ask_after_existing_asset_repair(
                    root, entry.slug, guidance, _sanitize_reason(exc),
                )
            if (fail_decision.action == "ticket" and not guided_scope_rejection
                    and not needs_asset_failure and not asked_about_asset):
                incidents.open_ticket(root, entry.slug, fail_inc, cause=fail_inc.message or _sanitize_reason(exc))
            _record_code_changes(root, entry.slug, deps, report, before, role=owner_role.id)
            agent_outcome = ("returned_out_of_scope" if scope_rejected or fail_inc.code.startswith("scope.")
                             else "submission_rejected")
            _record_outcome(report, entry.slug, agent_outcome)
            blocked_reason = f"bước {step} lỗi: {_sanitize_reason(exc)}"
            if mark_blocked_on_failure:
                _mark_blocked(root, entry.slug, blocked_reason, report, failure=fail_inc)
                if incidents.review_stage(fail_inc, exhausted=True):
                    from healthvideo.workflows.repair_service import (
                        escalate_review_budget_exhausted,
                    )

                    escalate_review_budget_exhausted(
                        root, entry.slug, project_dir, detail=blocked_reason, invoke=deps.invoke,
                    )
            return "blocked", None, None, {"error": blocked_reason, "agent_outcome": agent_outcome,
                                           "incident": fail_inc, "charge_edit_attempt": (
                                               agent_returned and fail_inc.klass in {
                                                   "deterministic_data", "content_quality",
                                               }
                                           )}
        finally:
            if scoped_product:
                if not product_finalized and restore_repair is not None:
                    restore_repair()
                product_review.clear_repair_checkpoint(project_dir)

        if step == "draft" and station07_edit and scoped_script:
            script = script_review.script_path(project_dir)
            if script.read_bytes() == checkpoint[script]:
                reason = _extract_agent_reason(result.log_path)
                scenes, issues = doctor_questions.script_scope_return(root, project_dir, station07_edit, reason)
                if scenes:
                    record_fix_attempt(
                        root, entry.slug, revision=_active_revision_id(project_dir), step=step,
                        owner_role=owner_role.id, scenes=scenes, issues=issues, outcome="no_change",
                        rejection=reason,
                    )
                    _record_outcome(report, entry.slug, "returned_out_of_scope")
                    _record_code_changes(root, entry.slug, deps, report, before, role=owner_role.id)
                    return "rerouted", result.log_path, None, None

        if not result.ok:
            if is_project_paused(root, entry.slug):
                return "paused", result.log_path, None, None
            if granular and _agent_timed_out(result):
                cp = storyboard_parts.record_checkpoint(
                    parts_root, timed_out=True, previous_ok=before_ok_parts,
                )
                if cp["added_parts"]:
                    if not agent_returned:
                        incidents.record_agent_result(root, entry.slug, pre_incident, now)
                    _record_code_changes(root, entry.slug, deps, report, before, role=owner_role.id)
                    return "partial", result.log_path, None, {
                        "error": "Phân cảnh hết giờ nhưng đã lưu checkpoint từng phần.",
                        "checkpoint": cp,
                    }
                if cp["consecutive_timeouts_without_progress"] >= 2:
                    stalled_inc = incidents.Incident(
                        _active_revision_id(project_dir),
                        step,
                        "timeout.no_progress",
                        incidents.Target(file="storyboard/parts"),
                        storyboard_parts.checkpoint_input_hash(parts_root),
                        "code_defect",
                        message="Hai lượt storyboard_design liên tiếp hết giờ không thêm phần nào.",
                        evidence=(str(result.log_path),) if result.log_path else (),
                    )
                    now = production_retry._now()
                    incidents._record_attempt_at(root, entry.slug, stalled_inc, "failed", now,
                                                 consume_release=False)
                    stalled_decision = incidents.preview_decision(root, entry.slug, stalled_inc, now=now)
                    if stalled_decision.action == "ticket" and _is_needs_asset_failure(
                        project_dir, stalled_inc,
                    ):
                        reason = stalled_inc.message
                    elif stalled_decision.action == "ticket":
                        incidents.open_ticket(
                            root,
                            entry.slug,
                            stalled_inc,
                            cause=stalled_inc.message,
                            files=("storyboard/parts-checkpoint.yaml",),
                        )
                        reason = f"Chờ dev lead sửa code: {stalled_inc.message}"
                    else:
                        reason = f"Chờ dev lead sửa code: {stalled_inc.message}"
                    _record_code_changes(root, entry.slug, deps, report, before, role=owner_role.id)
                    if mark_blocked_on_failure:
                        _mark_blocked(root, entry.slug, reason, report, log_path=result.log_path, failure=stalled_inc)
                    return "blocked", result.log_path, None, {
                        "error": reason,
                        "decision": stalled_decision,
                        "checkpoint": cp,
                        "incident": stalled_inc,
                    }
            failure = RuntimeError(
                f"agent {result.agent} thất bại ở bước {step}; log_path: {result.log_path}"
            )
            try:
                detail = result.log_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                detail = ""
            if missing_review:
                failure = RuntimeError(missing_review)
                detail = missing_review
            elif detail:
                # Evidence is summarized independently of the CLI failure kind.
                failure = RuntimeError(f"agent {result.agent} thất bại ở bước {step}: {detail}")
            fail_inc = _failure_incident_from_result(project_dir, step, fingerprint, result)
            if not agent_returned:
                fail_inc = replace(fail_inc, details={**(fail_inc.details or {}), "agent_interrupted": True})
            observed_fp = agent_fingerprint(root, project_dir, step, brief_context)
            with _topic_lock(entry.slug):
                record_agent_failure(
                    root,
                    project_dir,
                    step,
                    fingerprint,
                    getattr(result, "failure_kind", None),
                    failure,
                    observed_fingerprint=observed_fp,
                    failure=fail_inc,
                )
            now = production_retry._now()
            incidents._record_attempt_at(root, entry.slug, fail_inc, "failed", now,
                                         consume_release=False)
            fail_decision = incidents.preview_decision(root, entry.slug, fail_inc, now=now)
            asked_about_asset = False
            if fail_inc.klass == "deterministic_data" and guidance and guidance.get("step") == step:
                from healthvideo.workflows.repair_service import (
                    ask_after_existing_asset_repair,
                )

                asked_about_asset = ask_after_existing_asset_repair(
                    root, entry.slug, guidance, fail_inc.message or _sanitize_reason(failure),
                )
            if fail_decision.action == "ticket" and not asked_about_asset and not _is_needs_asset_failure(
                project_dir, fail_inc,
            ):
                already_opened = (
                    fail_inc.code == "agent.shared_code_write"
                    and any(
                        t.get("slug") == entry.slug and t.get("code") == "agent.shared_code_write"
                        for t in incidents.open_tickets(root)
                    )
                )
                if not already_opened:
                    incidents.open_ticket(root, entry.slug, fail_inc, cause=fail_inc.message)
            _record_code_changes(root, entry.slug, deps, report, before, role=owner_role.id)
            blocked_reason = (
                fail_inc.message
                if fail_inc.code == "agent.environment_permission"
                else f"agent {result.agent} thất bại ở bước {step}"
            )
            if missing_review:
                blocked_reason = f"{blocked_reason}. {missing_review}"
            if is_fixer:
                fx_scenes, fx_issues = _extract_fix_context(root, project_dir, step, extra_text=detail)
                record_fix_attempt(
                    root,
                    entry.slug,
                    revision=_active_revision_id(project_dir),
                    step=step,
                    owner_role=owner_role.id,
                    scenes=fx_scenes,
                    issues=fx_issues,
                    outcome="rejected",
                    rejection=blocked_reason,
                )
            if mark_blocked_on_failure:
                _mark_blocked(
                    root,
                    entry.slug,
                    blocked_reason,
                    report,
                    log_path=result.log_path,
                    failure=fail_inc,
                )
            return "blocked", result.log_path, None, {
                "error": blocked_reason, "decision": fail_decision, "incident": fail_inc,
                "charge_edit_attempt": fail_inc.klass in {"deterministic_data", "content_quality"},
            }

        if granular and parts_errors and result.ok:
            cp = storyboard_parts.record_checkpoint(
                parts_root, timed_out=False, previous_ok=before_ok_parts,
            )
            _record_code_changes(root, entry.slug, deps, report, before, role=owner_role.id)
            after_parts = storyboard_parts.part_status(parts_root)
            progress = bool(cp["added_parts"]) or any(
                st == 'ok' and parts_before.get(scene_id) != 'ok'
                for scene_id, st in after_parts.items()
            )
            reason = 'Phân cảnh chưa hoàn tất:\n' + '\n'.join(parts_errors)
            assembly = parts_root / "storyboard/parts-validation.yaml"
            if progress and not (assembly.is_file() and all(status == 'ok' for status in after_parts.values())):
                incidents.record_attempt(root, entry.slug, pre_incident, "agent_progress")
                return 'partial', result.log_path, None, {'error': reason, 'checkpoint': cp}
            part_details = storyboard_parts.part_details(parts_root)
            absent = {scene: message for scene, (status, message) in part_details.items()
                      if status == "needs_asset"}
            failure = incidents.Incident(
                _active_revision_id(project_dir), step,
                "needs_asset.missing" if absent else "agent.validation.storyboard_parts",
                incidents.Target(file="storyboard/parts", scene=next(iter(absent)) if len(absent) == 1 else None),
                fingerprint, "deterministic_data", reason,
                details={"scenes": list(absent), "missing": list(absent.values())} if absent else None,
            )
            if not absent and assembly.is_file():
                stored = read_yaml(assembly).get("incident")
                if stored and stored.get("revision") == failure.revision:
                    failure = replace(incidents.incident_from_data(stored), input_hash=fingerprint)
            _record_agent_validation_failure(
                root, entry.slug, project_dir, step, brief_context, fingerprint, reason, failure=failure,
                log_path=result.log_path, discarded_locked_output=failure.target.scene in locked_edits,
            )
            _record_outcome(report, entry.slug, "submission_rejected")
            if is_fixer:
                fx_scenes, fx_issues = _extract_fix_context(root, project_dir, step, extra_text=reason)
                record_fix_attempt(
                    root,
                    entry.slug,
                    revision=_active_revision_id(project_dir),
                    step=step,
                    owner_role=owner_role.id,
                    scenes=fx_scenes,
                    issues=fx_issues,
                    outcome="rejected",
                    rejection=reason,
                )
            if mark_blocked_on_failure:
                _mark_blocked(root, entry.slug, reason, report, log_path=result.log_path, failure=failure)
            return 'blocked', result.log_path, None, {
                'error': reason, 'agent_outcome': 'submission_rejected', 'incident': failure,
            }

        if granular and result.ok and not parts_errors:
            (parts_root / storyboard_parts.CHECKPOINT_FILE).unlink(missing_ok=True)

        target_changed = asset_repair_changed or (
            fix_targets_after != fix_targets_before
            if (fix_targets_before is not None and fix_targets_after is not None)
            else True
        )
        agent_reason = "" if target_changed else _extract_agent_reason(result.log_path)
        if not defer_validation_record:
            observed_fp = agent_fingerprint(root, project_dir, step, brief_context)
            with _topic_lock(entry.slug):
                record_agent_failure(
                    root,
                    project_dir,
                    step,
                    fingerprint,
                    "validation",
                    incidents.validation_error(step, "agent.validation.output", _step_default_target(step),
                                               f"bước {step}: đầu ra hoặc trạng thái chưa hợp lệ"),
                    observed_fingerprint=observed_fp,
                )
            if is_fixer or step == "revise_product":
                fx_scenes, fx_issues = _extract_fix_context(root, project_dir, step, extra_text=agent_reason)
                record_fix_attempt(
                    root,
                    entry.slug,
                    revision=_active_revision_id(project_dir),
                    step=step,
                    owner_role=owner_role.id,
                    scenes=fx_scenes,
                    issues=fx_issues,
                    outcome="accepted" if target_changed else "no_change",
                    rejection="" if target_changed else agent_reason,
                )
        _record_code_changes(root, entry.slug, deps, report, before, role=owner_role.id)
        return "ok", result.log_path, reviewed_hash, {
            "fingerprint": fingerprint,
            "pre_incident": pre_incident,
            "is_fixer": is_fixer,
            "owner_role": owner_role.id,
            "target_changed": target_changed,
            "agent_reason": agent_reason,
            **({"review_event_id": budget_event} if budget_event else {}),
            **({"untouched_prior_review": True} if untouched_prior_review else {}),
            **(
                {"prior_review": (report_path, prior_review_bytes, prior_review_times)}
                if preserve_review and prior_review_bytes is not None and report_path is not None
                else {}
            ),
            **({"storyboard_changed": True} if storyboard_changed else {}),
            **({"remaining_asset_scenes": remaining_asset_scenes} if remaining_asset_scenes is not None else {}),
        }


def _record_agent_validation_failure(
    root: Path,
    slug: str,
    project_dir: Path,
    step: str,
    brief_context: str,
    pre_fingerprint: str | None,
    reason: str,
    *,
    failure: incidents.Incident | None = None,
    log_path: Path | None = None,
    discarded_locked_output: bool = False,
) -> incidents.Incident:
    """Record a concrete post-step validation error in the hold ledger once."""
    observed = agent_fingerprint(root, project_dir, step, brief_context)
    fingerprint = pre_fingerprint or observed
    failure = (replace(failure, revision=failure.revision or _active_revision_id(project_dir),
                       input_hash=failure.input_hash or fingerprint)
               if failure is not None else
               incidents.Incident(_active_revision_id(project_dir), step, "agent.validation.output",
                                  _step_default_target(step), fingerprint, "deterministic_data", reason))
    if log_path is not None and str(log_path) not in failure.evidence:
        failure = replace(failure, evidence=(*failure.evidence, str(log_path)))
    with _topic_lock(slug):
        record_agent_failure(
            root,
            project_dir,
            step,
            fingerprint,
            "validation",
            incidents.IncidentError(failure),
            observed_fingerprint=observed,
            failure=failure,
        )
    incidents.record_attempt(root, slug, failure,
                             "locked_output_discarded" if discarded_locked_output else "validation_rejected")
    return failure


def _revision_root_or_error(project_dir: Path) -> tuple[Path | None, str | None]:
    project_yaml = project_dir / "project.yaml"
    if not project_yaml.is_file():
        return None, "thiếu project.yaml"
    try:
        return resolve_project_layout(project_dir).artifact_root, None
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        return None, f"project.yaml chưa hợp lệ: {_sanitize_reason(exc)}"


def _posts_validation_problem(project_dir: Path) -> str | None:
    revision_root, root_err = _revision_root_or_error(project_dir)
    if revision_root is None:
        return f"{POSTS_ARTIFACT} chưa hợp lệ ({root_err})"
    if not (revision_root / POSTS_ARTIFACT).is_file():
        return f"thiếu {POSTS_ARTIFACT}"
    try:
        issues = check_revision_posts(revision_root)
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        return f"{POSTS_ARTIFACT} chưa hợp lệ: {_sanitize_reason(exc)}"
    if issues:
        return f"{POSTS_ARTIFACT} chưa hợp lệ: {'; '.join(issues[:4])}"
    return None


def _diagnose_posts_error(project_dir: Path) -> str:
    return _posts_validation_problem(project_dir) or f"{POSTS_ARTIFACT} chưa hợp lệ"


def _voice_prep_validation_problem(project_dir: Path) -> str | None:
    revision_root, root_err = _revision_root_or_error(project_dir)
    if revision_root is None:
        return f"{VOICE_PREP_ARTIFACT} chưa hợp lệ ({root_err})"
    vp_path = revision_root / VOICE_PREP_ARTIFACT
    if not vp_path.is_file():
        return f"thiếu {VOICE_PREP_ARTIFACT}"
    script_path = revision_root / "script" / "script.yaml"
    if not script_path.is_file():
        return f"thiếu script/script.yaml để đối chiếu {VOICE_PREP_ARTIFACT}"
    try:
        sheet = VoicePrepSheet.model_validate(read_agent_yaml(vp_path))
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        return f"{VOICE_PREP_ARTIFACT} chưa hợp lệ: {_sanitize_reason(exc)}"
    try:
        script_data = read_yaml(script_path)
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        return f"script/script.yaml chưa hợp lệ: {_sanitize_reason(exc)}"
    expected_hash = canonical_json_hash(script_data)
    if sheet.script_hash != expected_hash:
        return (
            f"voice-prep.yaml script_hash lệch "
            f"(trong {VOICE_PREP_ARTIFACT}: {sheet.script_hash[:12]}, script hiện tại: {expected_hash[:12]})"
        )
    return None


def _diagnose_voice_prep_error(project_dir: Path) -> str:
    return _voice_prep_validation_problem(project_dir) or f"{VOICE_PREP_ARTIFACT} chưa hợp lệ"


def _shorts_plan_validation_problem(project_dir: Path) -> str | None:
    revision_root, root_err = _revision_root_or_error(project_dir)
    if revision_root is None:
        return f"{SHORTS_PLAN_ARTIFACT} chưa hợp lệ ({root_err})"
    dist = project_distribution(project_dir)
    if dist == TIKTOK_FULL_DISTRIBUTION:
        return None
    if dist == SERIES_DISTRIBUTION:
        try:
            load_estimated_series_plan(revision_root)
        except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
            return f"{SERIES_PLAN_ARTIFACT} chưa hợp lệ: {_sanitize_reason(exc)}"
        return None
    plan_path = revision_root / SHORTS_PLAN_ARTIFACT
    if not plan_path.is_file():
        return f"thiếu {SHORTS_PLAN_ARTIFACT}"
    try:
        plan = ShortsPlan.model_validate(read_agent_yaml(plan_path))
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        return f"{SHORTS_PLAN_ARTIFACT} chưa hợp lệ: {_sanitize_reason(exc)}"
    script_path = revision_root / "script" / "script.yaml"
    board_path = revision_root / "storyboard" / "storyboard.yaml"
    if not script_path.is_file():
        return f"thiếu script/script.yaml để đối chiếu {SHORTS_PLAN_ARTIFACT}"
    if not board_path.is_file():
        return f"thiếu storyboard/storyboard.yaml để đối chiếu {SHORTS_PLAN_ARTIFACT}"
    try:
        expected_hash = canonical_json_hash(
            {"script": read_yaml(script_path), "storyboard": read_yaml(board_path)}
        )
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        return f"không đọc được script/storyboard để đối chiếu {SHORTS_PLAN_ARTIFACT}: {_sanitize_reason(exc)}"
    if plan.revision_hash != expected_hash:
        return (
            f"{SHORTS_PLAN_ARTIFACT} revision_hash lệch "
            f"(trong file: {plan.revision_hash[:12]}, hiện tại: {expected_hash[:12]})"
        )
    try:
        from healthvideo.workflows.shorts_plan import sync_shorts_plan_to_clip_plan

        sync_shorts_plan_to_clip_plan(revision_root)
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        return f"{SHORTS_PLAN_ARTIFACT} chưa hợp lệ: {_sanitize_reason(exc)}"
    return None


def _diagnose_shorts_plan_error(project_dir: Path) -> str:
    return _shorts_plan_validation_problem(project_dir) or f"{SHORTS_PLAN_ARTIFACT} chưa hợp lệ"


def _existing_invalid_shorts_plan(deps: RunDeps, project_dir: Path) -> bool:
    """Missing plans keep the original visual-first order for new projects."""
    dist = project_distribution(project_dir)
    if dist == TIKTOK_FULL_DISTRIBUTION:
        return False
    revision_root, _ = _revision_root_or_error(project_dir)
    artifact = (SERIES_PLAN_ARTIFACT if dist == SERIES_DISTRIBUTION
                else SHORTS_PLAN_ARTIFACT)
    return (revision_root is not None
            and (revision_root / artifact).is_file()
            and not deps.shorts_plan_ready(project_dir))


def _diagnose_script_error(revision_root: Path) -> str | None:
    script_path = revision_root / "script" / "script.yaml"
    if not script_path.is_file():
        return "thiếu script/script.yaml"
    try:
        script = Script.model_validate(read_agent_yaml(script_path))
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        return f"script/script.yaml chưa hợp lệ: {_sanitize_reason(exc)}"
    if not script.lines:
        return "script/script.yaml chưa có dòng lời thoại nào"
    if script.format_profile == "hook_outro_v1":
        from healthvideo.domain.long_form import long_form_lines

        outro = long_form_lines(script)[-1]
        if outro.purpose != "outro" or outro.text not in {CHANNEL_OUTRO_TEXT, OUTRO_TEXT}:
            return "M6.4 final outro must match pinned text (outro cuối trong script/script.yaml chưa khớp mẫu pin)"
    claims: list[EvidenceClaim] = []
    ledger_path = revision_root / "evidence" / "ledger.yaml"
    if ledger_path.is_file():
        try:
            ledger_raw = read_yaml(ledger_path)
            claims = [
                EvidenceClaim.model_validate(item)
                for item in (ledger_raw.get("claims") or [])
            ]
        except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
            return f"evidence/ledger.yaml chưa hợp lệ: {_sanitize_reason(exc)}"
    explainer = None
    explainer_path = revision_root / "explainer" / "explainer.yaml"
    if explainer_path.is_file():
        try:
            explainer = read_explainer(revision_root)
        except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
            return f"explainer/explainer.yaml chưa hợp lệ: {_sanitize_reason(exc)}"
    elif script.format_profile == "explain_first_v1":
        return "thiếu explainer/explainer.yaml (bắt buộc cho explain_first_v1)"
    project_dir = (
        revision_root.parent.parent
        if revision_root.parent.name == "revisions"
        else revision_root
    )
    is_pb = is_myth_rebuttal_project(project_dir)
    if is_pb or claims or explainer is not None or script.format_profile == "explain_first_v1":
        qa_issues = [
            f"{iss.line_id or 'script'}:{iss.code}({iss.message})"
            for iss in review_script(
                script,
                claims,
                [],
                explainer=explainer,
                is_pb=is_pb,
                project_dir=project_dir,
            )
            if iss.severity == "error"
        ]
        if qa_issues:
            return f"script/script.yaml lỗi QA: {'; '.join(qa_issues[:4])}"
    style_blocks = [
        f"{iss.line_id}:{iss.rule}({iss.excerpt})"
        for iss in lint_script_style(script)
        if iss.severity == "block"
    ]
    if style_blocks:
        return f"script/script.yaml vi phạm văn phong: {'; '.join(style_blocks[:4])}"
    return None


def _diagnose_unchanged_state(
    deps: RunDeps, project_dir: Path, step: str, state: WorkflowState
) -> str:
    prefix = f"agent không làm đổi trạng thái ({step}, trạng thái {state.value})"
    revision_root, root_err = _revision_root_or_error(project_dir)
    if revision_root is None:
        return f"{prefix}: {root_err}"

    if step == "research":
        expert_err = _expert_unfinished(project_dir, deps, state)
        if expert_err:
            return f"{prefix}: {expert_err}"
        if state == WorkflowState.TOPIC_SELECTED and not (revision_root / "evidence" / "question.yaml").is_file():
            return f"{prefix}: thiếu evidence/question.yaml (agent chưa tạo câu hỏi nghiên cứu PICO)"
        ledger_path = revision_root / "evidence" / "ledger.yaml"
        if not ledger_path.is_file():
            return f"{prefix}: thiếu evidence/ledger.yaml (agent chưa hoàn tất tổng hợp chứng cứ)"
        try:
            ledger_raw = read_yaml(ledger_path)
            if not isinstance(ledger_raw, Mapping):
                return f"{prefix}: evidence/ledger.yaml phải là mapping YAML"
            for rec in ledger_raw.get("records") or []:
                SourceRecord.model_validate(rec)
            for cl in ledger_raw.get("claims") or []:
                EvidenceClaim.model_validate(cl)
        except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
            return f"{prefix}: evidence/ledger.yaml chưa hợp lệ: {_sanitize_reason(exc)}"
        explainer_path = revision_root / "explainer" / "explainer.yaml"
        if not explainer_path.is_file():
            return f"{prefix}: thiếu explainer/explainer.yaml"
        try:
            read_explainer(revision_root)
        except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
            return f"{prefix}: explainer/explainer.yaml chưa hợp lệ: {_sanitize_reason(exc)}"
        return f"{prefix}: tệp chứng cứ đã có nhưng agent chưa gọi lệnh chuyển sang evidence_ready"

    if step in {"draft", "revise_medical"}:
        script_err = _diagnose_script_error(revision_root)
        if script_err:
            return f"{prefix}: {script_err}"
        if (revision_root / "storyboard" / "storyboard.yaml").is_file():
            sb_err = storyboard_validation_error(project_dir)
            if sb_err:
                return f"{prefix}: {sb_err}"
        if step == "revise_medical" and (revision_root / VOICE_PREP_ARTIFACT).is_file():
            vp_err = _voice_prep_validation_problem(project_dir)
            if vp_err:
                return f"{prefix}: {vp_err}"
        return f"{prefix}: agent chưa gọi lệnh nộp để chuyển trạng thái từ {state.value}"

    if step == "revise_production":
        if err := _presentation_approval_error(revision_root):
            return f"{prefix}: {err}"
        if (revision_root / "storyboard" / "storyboard.yaml").is_file() and not deps.storyboard_ready(project_dir):
            sb_err = storyboard_validation_error(project_dir) or "storyboard.yaml chưa hợp lệ"
            return f"{prefix}: {sb_err}"
        if (revision_root / POSTS_ARTIFACT).is_file() and not deps.posts_ready(project_dir):
            return f"{prefix}: {_diagnose_posts_error(project_dir)}"
        if (revision_root / VOICE_PREP_ARTIFACT).is_file() and not deps.voice_prep_ready(project_dir):
            return f"{prefix}: {_diagnose_voice_prep_error(project_dir)}"
        if (revision_root / SHORTS_PLAN_ARTIFACT).is_file() and not deps.shorts_plan_ready(project_dir):
            return f"{prefix}: {_diagnose_shorts_plan_error(project_dir)}"
        return (
            f"{prefix}: agent không thay đổi trạng thái {state.value} "
            "(chưa gọi lệnh nộp sau sửa dựng hoặc yêu cầu chạm tệp khóa cổng y khoa)"
        )

    return f"{prefix}: agent hoàn tất nhưng chưa chuyển trạng thái"


def _validate_nonstate_agent_step(
    deps: RunDeps, project_dir: Path, step: str
) -> incidents.Incident | None:
    code = "agent.validation.output"
    target = _step_default_target(step)
    if step == "posts" and not deps.posts_ready(project_dir):
        detail = _diagnose_posts_error(project_dir)
    elif step == "storyboard_design" and not deps.storyboard_ready(project_dir):
        failure = storyboard_failure(project_dir)
        if failure is not None:
            return replace(failure, message=f"agent không làm đổi trạng thái ({step}): {failure.message}")
        detail = "storyboard.yaml chưa hợp lệ"
    elif step == "voice_prep" and not deps.voice_prep_ready(project_dir):
        detail = _diagnose_voice_prep_error(project_dir)
    elif step == "shorts_plan" and not deps.shorts_plan_ready(project_dir):
        code, detail = "shorts_plan.invalid", _diagnose_shorts_plan_error(project_dir)
    else:
        return None
    return incidents.Incident(_active_revision_id(project_dir), step, code, target, "", "deterministic_data",
                              f"agent không làm đổi trạng thái ({step}): {detail}")


def _validate_agent_step_files(project_dir: Path, step: str) -> None:
    """Catch direct writes too; never inspect historical review archives/snapshots."""
    revision, _ = _revision_root_or_error(project_dir)
    if revision is None:
        return  # Existing schema/state validation reports missing or invalid projects.
    script = ('script/script.yaml', 'script/outline.yaml', 'script/questions.yaml')
    visuals = ('storyboard/storyboard.yaml', 'assets/asset-manifest.yaml', 'script/clip-plan.yaml')
    outputs = {
        'research': ('evidence/question.yaml', 'evidence/claims.yaml', 'evidence/records.yaml',
                     'evidence/ledger.yaml', expert.EXPERT_BRIEF, 'explainer/explainer.yaml',
                     expert.QUESTIONS),
        'draft': script,
        'revise_medical': script + visuals,
        'storyboard_design': visuals,
        'voice_prep': (VOICE_PREP_ARTIFACT,),
        'shorts_plan': (SHORTS_PLAN_ARTIFACT,),
        'posts': (POSTS_ARTIFACT,),
        'script_review': ('reviews/script-review.yaml',),
        'product_review': (product_review.REPORT,),
        'visual_review': ('reviews/visual-review.yaml',),
        'revise_product': visuals + (POSTS_ARTIFACT, SHORTS_PLAN_ARTIFACT, VOICE_PREP_ARTIFACT),
        'revise_production': visuals + (POSTS_ARTIFACT,),
    }
    for relative in outputs.get(step, ()):
        path = revision / relative
        if path.is_file():
            try:
                read_agent_text(path)
            except AgentEncodingError as error:
                raise incidents.encoding_error(step, relative, error) from error


def _execute_produce(
    root: Path,
    deps: RunDeps,
    entry: QueueEntry,
    project_dir: Path,
    report: RunReport,
    *,
    ticket_incident: incidents.Incident | None = None,
) -> tuple[bool | None, str | None, Exception | None]:
    """Return True on completion, False on failure, and None when dispatch must wait."""
    from contextlib import ExitStack

    if is_project_paused(root, entry.slug) or app_update.update_pending(root):
        return None, "Lượt dựng đang chờ xưởng tiếp tục.", None
    rev_id = _active_revision_id(project_dir)
    state = deps.read_state(project_dir)
    brief = decision._brief(root, entry.slug)
    fp = agent_fingerprint(root, project_dir, "produce", "")
    prod_inc = ticket_incident or production_retry.production_incident(root, entry.slug, project_dir=project_dir)
    if prod_inc is not None and prod_inc.revision != rev_id:
        prod_inc = None
    if prod_inc is None:
        stalled = decision.stalled_submission(root, project_dir, state, "produce", brief)
        if stalled:
            decision.prepare_exit(root, entry.slug, stalled)
            return False, stalled.reason, None
        prod_inc = incidents.Incident(
            revision=rev_id,
            station="produce",
            code="dispatch",
            target=incidents.Target(file="storyboard/storyboard.yaml"),
            input_hash=fp,
            klass="transient",
        )
    with ExitStack() as claim_stack:
        claimed = claim_stack.enter_context(incidents.claim_incident(root, entry.slug, prod_inc.key()))
        if not claimed:
            return None, "bước produce đang được tiến trình khác giữ khóa", None
        progress_before = decision.submission_fingerprint(root, project_dir, state, "produce", brief)
        produce = deps.python_steps["produce"]
        with gpu_mutex(root, wait=False) as acquired:
            if not acquired:
                return None, "Lượt dựng đang chờ GPU.", None
            claim_stack.enter_context(_production_running(root, entry.slug))
            if is_project_paused(root, entry.slug) or app_update.update_pending(root):
                return None, "Lượt dựng đang chờ xưởng tiếp tục.", None
            now = production_retry._now()
            dispatch = incidents.preview_decision(root, entry.slug, prod_inc, now=now, dispatch=True)
            if dispatch.action == "run":
                if ticket_incident and not product_review.reset_cycle_for_rebuild(
                    project_dir, reason=ticket_incident.code, advance_cycle=False,
                ):
                    return None, "Lượt dựng đang chờ cập nhật trạng thái sản phẩm.", None
                if prod_inc.code != "dispatch":
                    clear_agent_retry(root, entry.slug, "produce")
            dispatch = incidents.dispatch_decide(root, entry.slug, prod_inc, now=now, consume_station_tickets=True)
            if dispatch.action != "run":
                if dispatch.action == "ticket":
                    _record_outcome(report, entry.slug, "submission_rejected")
                    cause = prod_inc.message or dispatch.reason
                    files = (prod_inc.target.file,) if prod_inc.target.file else ()
                    incidents.open_ticket(root, entry.slug, prod_inc, cause=cause, files=files)
                    return False, f"Chờ dev lead sửa code: {cause}", None
                if dispatch.retry_at is not None:
                    return None, f"bước produce đang chờ thử lại lúc {dispatch.retry_at.isoformat()}", None
                return False, f"bước produce: {dispatch.reason}", None
            from healthvideo.workflows.produce import sync_presentation_before_produce

            sync_presentation_before_produce(project_dir)
            try:
                produce(project_dir)
            except Exception as exc:  # noqa: BLE001
                if (project_dir / "project.yaml").is_file() and "current medical approval" in str(exc):
                    outcome = _recover_presentation_drift_for_runner(root, project_dir, entry.slug)
                    if outcome.get("status") == "needs_revise_product":
                        _record_outcome(report, entry.slug, "submission_rejected")
                        return False, str(outcome.get("reason") or exc), None
                try:
                    failed_state = deps.read_state(project_dir)
                except Exception:  # noqa: BLE001
                    failed_state = WorkflowState.MEDICALLY_APPROVED
                record_failure(root, project_dir, failed_state, exc)
                _record_outcome(report, entry.slug, "submission_rejected")
                return False, _sanitize_reason(exc), exc
        incidents._record_attempt_at(root, entry.slug, prod_inc, "submitted", production_retry._now())
        clear_retry(root, entry.slug)
        from healthvideo.workflows import repair_service

        repair_service.reconcile_stale_repair_incident(root, entry.slug)
        decision.record_submission(
            root, project_dir, "produce", progress_before,
            decision.submission_fingerprint(root, project_dir, deps.read_state(project_dir), "produce", brief),
        )
        _record_outcome(report, entry.slug, "submitted")
        return True, None, None


def _execute_python_step(
    root: Path,
    deps: RunDeps,
    entry: QueueEntry,
    project_dir: Path,
    report: RunReport,
    step: str,
) -> tuple[bool | None, str | None, incidents.Incident | None]:
    """Run a non-produce Python step inside an incident claim/dispatch_decide/record_attempt gate."""
    from contextlib import ExitStack

    rev_id = _active_revision_id(project_dir)
    fp = agent_fingerprint(root, project_dir, step, "")
    prior_failed = _matching_failed_incident(root, entry.slug, rev_id, step, fp)
    if prior_failed is None:
        py_inc = incidents.Incident(rev_id, step, "dispatch", _step_default_target(step), fp, "deterministic_data")
    else:
        py_inc = prior_failed
    with ExitStack() as claim_stack:
        claimed = claim_stack.enter_context(incidents.claim_incident(root, entry.slug, py_inc.key()))
        if not claimed:
            return None, f"bước {step} đang được tiến trình khác giữ khóa", None
        if is_project_paused(root, entry.slug):
            return None, None, None
        if app_update.update_pending(root):
            return None, f"bước {step} đang chờ cập nhật app.", None
        dispatch = incidents.dispatch_decide(
            root, entry.slug, py_inc, now=production_retry._now(), consume_station_tickets=True,
        )
        if dispatch.action != "run":
            if dispatch.action == "ticket":
                _record_outcome(report, entry.slug, "submission_rejected")
                cause = py_inc.message or dispatch.reason
                files = (py_inc.target.file,) if py_inc.target.file else ()
                incidents.open_ticket(root, entry.slug, py_inc, cause=cause, files=files)
                return False, f"Chờ dev lead sửa code: {cause}", py_inc
            if dispatch.retry_at is not None:
                return None, f"bước {step}: {dispatch.reason}", None
            return False, f"bước {step}: {dispatch.reason}", py_inc
        try:
            deps.python_steps[step](project_dir)
        except Exception as exc:  # noqa: BLE001 — one failing topic is blocked, the queue keeps going
            now = production_retry._now()
            fail_inc = incidents.exception_incident(exc, revision=rev_id, station=step, input_hash=fp)
            if fail_inc.target == incidents.Target():
                fail_inc = replace(fail_inc, target=_step_default_target(step))
            incidents._record_attempt_at(root, entry.slug, fail_inc, "failed", now)
            if fail_inc.code == "evidence_update_share_exceeded" and fail_inc.station == "submit_medical":
                resolution = auto_resolution.auto_resolve(root, entry.slug, fail_inc, retry_existing=True)
                if resolution.role:
                    _mark_advanced(root, entry.slug, report)
                    return None, None, None
            fail_decision = incidents.preview_decision(root, entry.slug, fail_inc, now=now)
            if fail_decision.action == "ticket" and not fail_inc.code.startswith("unclassified."):
                incidents.open_ticket(root, entry.slug, fail_inc, cause=fail_inc.message or _sanitize_reason(exc))
            return False, f"{type(exc).__name__}: {exc}", fail_inc
        incidents._record_attempt_at(root, entry.slug, py_inc, "submitted", production_retry._now())
        return True, None, None


def _run_parallel_branches(
    root: Path,
    deps: RunDeps,
    entry: QueueEntry,
    project_dir: Path,
    report: RunReport,
    *,
    branches: tuple[str, ...],
    brief_context: str,
    defer_dependency_failure: bool = False,
) -> tuple[str, int]:
    """Execute independent steps concurrently for the same topic with isolated log dirs."""
    outcomes: dict[str, tuple[str, Path | None, str | None, incidents.Incident | None]] = {}

    def run_branch(b_step: str) -> tuple[str, Path | None, str | None, incidents.Incident | None]:
        if b_step == "produce":
            ok, err, _ = _execute_produce(root, deps, entry, project_dir, report)
            if ok:
                return "ok", None, None, None
            if ok is None:
                return "waiting", None, None, None
            return ("blocked", None, f"bước produce lỗi: {err}",
                    production_retry.production_incident(root, entry.slug))
        b_log_dir = root / "topics" / "logs" / entry.slug / f"parallel-{b_step}"
        state = deps.read_state(project_dir)
        stalled = decision.stalled_submission(root, project_dir, state, b_step, brief_context)
        if stalled:
            decision.prepare_exit(root, entry.slug, stalled)
            return "blocked", None, stalled.reason, stalled.incident
        progress_before = decision.submission_fingerprint(root, project_dir, state, b_step, brief_context)
        status, log_p, _, meta = _run_agent_invocation(
            root,
            deps,
            entry,
            project_dir,
            report,
            step=b_step,
            brief_context=brief_context,
            log_dir=b_log_dir,
            defer_validation_record=True,
            mark_blocked_on_failure=False,
            allow_missing_storyboard=(b_step == "voice_prep" and "storyboard_design" in branches),
        )
        if status != "ok":
            if (meta or {}).get("agent_outcome") == "waiting_dependency":
                status = "waiting_dependency"
            return status, log_p, (meta or {}).get("error"), (meta or {}).get("incident")
        pre_inc = (meta or {}).get("pre_incident")
        if b_step == "posts":
            rev_posts, _ = _revision_root_or_error(project_dir)
            if rev_posts is not None:
                sync_revision_post_chapters(rev_posts)
        nonstate_failure = _validate_nonstate_agent_step(deps, project_dir, b_step)
        if nonstate_failure is not None:
            problem = nonstate_failure.message
            failure = _record_agent_validation_failure(
                root,
                entry.slug,
                project_dir,
                b_step,
                brief_context,
                (meta or {}).get("fingerprint"),
                problem,
                failure=nonstate_failure,
                log_path=log_p,
            )
            _record_deferred_fix_outcome(
                root, entry.slug, project_dir, b_step, meta, accepted=False, rejection=problem,
            )
            _record_outcome(report, entry.slug, "submission_rejected")
            if pre_inc is not None:
                incidents._record_attempt_at(
                    root, entry.slug, pre_inc, "failed", production_retry._now()
                )
            return "blocked", log_p, problem, failure
        _record_deferred_fix_outcome(root, entry.slug, project_dir, b_step, meta, accepted=True)
        if pre_inc is not None:
            incidents._record_attempt_at(
                root, entry.slug, pre_inc, "submitted", production_retry._now()
            )
        _record_outcome(report, entry.slug, "submitted")
        decision.record_submission(
            root, project_dir, b_step, progress_before,
            decision.submission_fingerprint(root, project_dir, deps.read_state(project_dir), b_step, brief_context),
        )
        with _topic_lock(entry.slug):
            clear_agent_retry(root, entry.slug, b_step)
        return "ok", log_p, None, None

    with ThreadPoolExecutor(max_workers=len(branches)) as pool:
        futures = {pool.submit(run_branch, b_step): b_step for b_step in branches}
        for future in as_completed(futures):
            b_step = futures[future]
            try:
                outcomes[b_step] = future.result()
            except Exception as exc:  # noqa: BLE001
                failure = incidents.exception_incident(exc, revision=_active_revision_id(project_dir), station=b_step)
                outcomes[b_step] = ("blocked", None, f"bước {b_step} lỗi: {_sanitize_reason(exc)}", failure)

    if any(outcomes[b_step][0] == "paused" for b_step in branches):
        return "paused", len(branches)
    blocked_items = [
        (b_step, *outcomes[b_step][1:]) for b_step in branches
        if outcomes[b_step][0] == "blocked"
        or (outcomes[b_step][0] == "waiting_dependency" and not defer_dependency_failure)
    ]
    if blocked_items:
        holds.set_section(holds.path_for(root, entry.slug), "model_until", None)
        with _REPORT_LOCK:
            if entry.slug in report.waiting_model:
                report.waiting_model.remove(entry.slug)
        parts = [
            f"{b_step}: {err}" if len(blocked_items) > 1 else err
            for b_step, _, err, _ in blocked_items
            if err
        ]
        combined_err = "; ".join(parts) or (
            f"nhánh song song lỗi ({', '.join(b for b, _, _, _ in blocked_items)})"
        )
        _, first_log, _, failure = next((item for item in blocked_items if item[3] is not None), blocked_items[0])
        _mark_blocked(root, entry.slug, combined_err, report, log_path=first_log, failure=failure,
                      station=blocked_items[0][0])
        return "blocked", len(branches)
    if any(outcomes[b_step][0] == "waiting_dependency" for b_step in branches):
        return "waiting_dependency", len(branches)
    if any(outcomes[b_step][0] == "waiting_model" for b_step in branches):
        return "waiting_model", len(branches)
    if any(outcomes[b_step][0] == "waiting" for b_step in branches):
        return "waiting", len(branches)
    if any(outcomes[b_step][0] == "partial" for b_step in branches):
        return "partial", len(branches)
    if "posts" in branches or "produce" in branches:
        rev_sync, _ = _revision_root_or_error(project_dir)
        if rev_sync is not None:
            sync_revision_post_chapters(rev_sync)
    with _topic_lock(entry.slug):
        clear_model_resume(root, entry.slug)
    _mark_advanced(root, entry.slug, report)
    return "ok", len(branches)


def _waiting_for_repair_idle(root: Path, slug: str, state: WorkflowState) -> bool:
    from healthvideo.workflows.repair_service import waiting_idle_for_topic

    return waiting_idle_for_topic(root, slug, state)


def _escalate_no_change_to_doctor(
    root: Path,
    entry: QueueEntry,
    project_dir: Path,
    step: str,
    report: RunReport,
    *,
    reason: str,
    log_path: Path | None,
    failure: incidents.Incident | None = None,
    needs_scope_expansion: bool = False,
    needs_asset: bool = False,
) -> None:
    if failure is None:
        revision_id = _active_revision_id(project_dir)
        failure = incidents.Incident(
            revision_id,
            step,
            incidents.AGENT_LOOP_CODE,
            _step_default_target(step),
            canonical_json_hash(["scope_expansion", revision_id, step, reason]),
            "doctor_decision",
            reason,
            evidence=(str(log_path),) if log_path else (),
            details={
                "loop_kind": "no_change",
                "needs_scope_expansion": needs_scope_expansion,
                "agent_reason": reason,
                **({"needs_asset": True} if needs_asset else {}),
            },
        )
    exit_action = decision.prepare_exit(
        root,
        entry.slug,
        decision.Action(
            "run", "factory", failure.message or reason, "ask_about_agent_loop", "factory",
            incident=failure,
        ),
    )
    if exit_action.kind == "ask_doctor":
        with _REPORT_LOCK:
            if entry.slug not in report.waiting_doctor:
                report.waiting_doctor.append(entry.slug)
    elif exit_action.kind == "run" and exit_action.step != "repair":
        _mark_advanced(root, entry.slug, report)
    else:
        _mark_blocked(root, entry.slug, exit_action.reason, report, log_path=log_path, failure=exit_action.incident)


def _queue_action(
    root: Path, slug: str, report: RunReport, deps: RunDeps, brief: str,
    state: WorkflowState | None,
) -> decision.Action:
    project = root / "projects" / slug
    context = {"state": state, "brief": brief, "model_now": datetime.now(UTC),
               "invalid_shorts": lambda: _existing_invalid_shorts_plan(deps, project),
               "visual_review_pending": lambda: deps.visual_review_pending(project)}
    action = decision.prepare_action(root, slug, at_step_boundary=True, **context)
    if (action.kind == "run" and action.step == "repair" and action.incident is not None
            and incidents.routing_code(action.incident).startswith("needs_asset.")):
        # This route writes scoped guidance or an escalation, without invoking a maker.
        from healthvideo.workflows.repair_service import repair_asset_hold

        if repair_asset_hold(root, slug, action.incident):
            action = decision.prepare_action(root, slug, at_step_boundary=True, **context)
    if (state == WorkflowState.DRAFT_READY and action.kind == "run" and action.step == "script_review"
            and _is_parts_validation_guidance(_active_leader_guidance(root, project))):
        # An answered Station 07 question can force review ahead of ordinary guidance.
        # Resolve the known input failure first, then let the same answer resume review.
        action = decision.Action("run", "factory", "Sửa part phân cảnh trước khi chấm kịch bản.",
                                 "storyboard_design", "storyboard_director", forced=True)
    bucket = {
        "ask_doctor": report.waiting_doctor, "await_gate": report.at_gate,
        "await_dev": report.blocked, "wait_model": report.waiting_model,
    }.get(action.kind)
    if (action.kind == "run" and action.step == "repair") or (action.kind == "wait_model" and action.retry):
        bucket = report.blocked
    if bucket is not None:
        with _REPORT_LOCK:
            if slug not in bucket:
                bucket.append(slug)
            # Report the manifest's gate position to legacy callers. Gate
            # invitations still require the independent approval eligibility check.
            if (action.kind == "await_dev" and action.step in {"submit_medical", "submit_video"}
                    and state in {WorkflowState.AWAITING_MEDICAL_REVIEW, WorkflowState.AWAITING_VIDEO_REVIEW}
                    and slug not in report.at_gate):
                report.at_gate.append(slug)
    return action


def _prepare_station07_visual(
    root: Path, project: Path, answer: doctor_questions.ScriptAnswer,
) -> tuple[str, dict[Path, dict | None]]:
    from healthvideo.workflows import storyboard_parts

    qid = answer.row['id']
    for ticket in incidents.open_tickets(root):
        if ticket['slug'] == project.name and answer.obsolete_ticket(ticket):
            change_request.supersede_station07_writer(project, qid, obsolete_ticket_at=ticket['opened_at'])
            incidents.mark_ticket_obsolete(root, ticket['id'], reason=f"Trạm 07: {qid}")
    if not answer.writer:
        change_request.supersede_station07_writer(project, qid, obsolete_ticket_at=None)
    doctor_text = answer.row['answer'].get('text') or ''
    context = {item['code']: item['summary'] for item in answer.row['context']}
    scopes = answer.pending_scenes or answer.visual
    notes = {
        scene: '\n'.join([
            f'{scene} — Trạm 07 ({qid}).',
            *(f'{code}: {context[code]}' for code in sorted(codes)),
            doctor_text,
        ]).strip()
        for scene, codes in scopes.items()
    }
    note = '\n'.join(notes.values())
    if answer.step == 'script_review':
        reset_for_doctor_guidance(project, qid, require_script_rewrite=False)
        if answer.released:
            incidents.dispatch_decide(root, project.name, answer.incident)
        return (
            'Chấm lại các issue sau khi đã sửa storyboard. '
            'Đối chiếu từng part và xác nhận trạng thái issue trong báo cáo.\n' + note, {}
        )

    revision = resolve_project_layout(project).artifact_root
    storyboard_parts.enabled(revision)  # Migrate eligible pre-gate boards.
    storyboard_parts.invalidate_scene(revision, answer.incident, scene_errors=notes)
    parts = [revision / 'storyboard/parts' / f'{scene}.yaml' for scene in scopes]
    return (
        'Sửa các part storyboard được giao theo hướng bác sĩ. Giữ nguyên lời đọc.\n' + note,
        {path: _station07_part(path) for path in parts},
    )


def _station07_part(path: Path) -> dict | None:
    from healthvideo.workflows.storyboard_parts import _scene

    return _scene(read_yaml(path)) if path.is_file() else None


def _run_topic(
    root: Path,
    deps: RunDeps,
    topic: QueueEntry,
    report: RunReport,
    *,
    once: bool = False,
    max_steps_per_topic: int = 20,
) -> bool:
    """Advance queued topics automatically until a review gate or blocker."""
    from healthvideo.workflows import conference_run, repair_service
    from healthvideo.workflows.external_revision import clear_obsolete_holds

    entries = [topic]

    for entry in entries:
        if app_update.update_pending(root):
            return False
        if is_project_paused(root, entry.slug):
            question = doctor_questions.open_question(root, entry.slug)
            if question and question.get('kind') not in doctor_questions.ALLOWED_KINDS:
                decision.prepare_action(root, entry.slug)
            continue
        # Dynamic rejection/answer instructions are already tracked as consumed
        # artifacts. Keep the queue brief stable when a failed agent mutates state.
        brief_context = json.dumps({"title": entry.title, "question": entry.question,
                                    "doctor_note": entry.doctor_note}, sort_keys=True)
        project_dir = root / "projects" / entry.slug

        steps_taken = 0
        while True:
            with chat.step_boundary(root, entry.slug) as claimed:
                if not claimed or app_update.update_pending(root):
                    break
                if is_project_paused(root, entry.slug):
                    break
                if (project_dir / "project.yaml").is_file():
                    clear_obsolete_holds(root, project_dir)
                    product_review.reconcile_doctor_question(root, project_dir)
                    repair_service.reconcile_stale_repair_incident(root, entry.slug)
                    change_request.ensure_pending_script_review_credit(project_dir)
                state = deps.read_state(project_dir) if project_dir.exists() else None
                action = _queue_action(root, entry.slug, report, deps, brief_context, state)
                if action.kind != "run" or action.step == "repair":
                    break
                if not project_dir.exists():
                    project_dir = deps.create_project(root, entry)
                    state = deps.read_state(project_dir)
                    action = _queue_action(root, entry.slug, report, deps, brief_context, state)
                    if action.kind != "run" or action.step == "repair":
                        break
                station07 = None
                station07_note = ""
                station07_parts = {}
                if action.incident and (action.incident.station, action.incident.code) == ("07", "stuck_issue"):
                    revision = action.incident.revision
                    station07 = doctor_questions.pending_script_answer(root, project_dir, revision)
                    if station07 is None or station07.step != action.step:
                        break
                    if station07.step == "draft":
                        if not doctor_questions.apply_script_answer(root, project_dir, station07):
                            break
                    else:
                        station07_note, station07_parts = _prepare_station07_visual(root, project_dir, station07)
                conference = None
                if action.conference_id:
                    conference = conference_run.pending(
                        root, resolve_project_layout(project_dir), deps.company,
                        conference_id=action.conference_id,
                        has_hold=bool(holds.block(root, entry.slug)
                                      or production_retry.production_incident(root, entry.slug,
                                                                              project_dir=project_dir)),
                    )
                    if conference is None or conference.request.conference_id != action.conference_id:
                        break
                    if action.step in {"case_conference", "conference_followup"}:
                        if steps_taken >= max_steps_per_topic:
                            break
                        conference_run.run(root, project_dir, conference, deps.company, deps.invoke)
                        steps_taken += 1
                        if once:
                            return True
                        continue
                pending_change = change_request.pending_note(project_dir)
                requests = change_request.pending(project_dir) if pending_change else []
                request_path = requests[-1][0] if requests else None
                pending_edit_script: tuple[Path, dict[str, Any]] | None = None
                touches_script: bool | None = None
                if (pending_change and requests and requests[-1][1].get('kind') == 'edit_script'
                        and (station07 is None or station07.step == "draft")
                        and state in {WorkflowState.DRAFT_READY, WorkflowState.NEEDS_MEDICAL_REVISION}):
                    req_path, req_data = requests[-1]
                    if int(req_data.get('attempts') or 0) >= change_request.MAX_EDIT_SCRIPT_ATTEMPTS:
                        change_request.mark_applied(project_dir, outcome='abandoned', request_path=req_path)
                        reset_for_doctor_guidance(project_dir, str(req_path), require_script_rewrite=False)
                        with _topic_lock(entry.slug):
                            clear_agent_retry(root, entry.slug, "draft")
                            clear_agent_retry(root, entry.slug, "revise_medical")
                            clear_model_resume(root, entry.slug)
                        chat.post_coordinator_notice(
                            root, entry.slug,
                            f"Yêu cầu sửa kịch bản đã thử quá {change_request.MAX_EDIT_SCRIPT_ATTEMPTS} lần; "
                            "tự đóng (abandoned) để tránh lặp.",
                            context=req_data.get('context') if isinstance(req_data.get('context'), dict) else {},
                        )
                        pending_change = change_request.pending_note(project_dir)
                        request_path = None
                    else:
                        if state == WorkflowState.NEEDS_MEDICAL_REVISION:
                            change_request.ensure_pending_script_review_credit(project_dir)
                        pending_edit_script = (req_path, req_data)
                        touches_script = _change_touches_script(project_dir, pending_change)
                        reset_for_doctor_guidance(project_dir, str(req_path), require_script_rewrite=touches_script)
                forced_step = action.step if action.forced else None
                conference_ticket = action.incident if conference and conference.saved.get("status") == "dev" else None
                step = action.step
                if (step == "product_review" and forced_step
                        and (project_dir / "project.yaml").is_file()
                        and product_review.render_is_stale(project_dir)):
                    step = "produce"
                from healthvideo.workflows.external_revision import (
                    is_external,
                    produce_external,
                )

                external_root, _ = _revision_root_or_error(project_dir)
                external = external_root is not None and is_external(external_root)
                if external and state is WorkflowState.AWAITING_MEDICAL_REVIEW:
                    try:
                        from healthvideo.workflows import (
                            script_review as external_script_review,
                        )

                        action = external_script_review.next_script_action(project_dir)
                        if action == 'script_review' and forced_step is None:
                            step = action
                    except ValueError as exc:
                        _mark_blocked(root, entry.slug, str(exc), report, error=exc, station="runner")
                        break
                if step is None:
                    with _REPORT_LOCK:
                        if state == WorkflowState.BLOCKED:
                            if entry.slug not in report.blocked:
                                report.blocked.append(entry.slug)
                        elif state in (WorkflowState.PACKAGED, WorkflowState.PUBLISHED_MANUAL):
                            pass  # finished topics are not waiting at any gate
                        else:
                            if entry.slug not in report.at_gate:
                                report.at_gate.append(entry.slug)
                    break

                retrying_production = False
                if step == 'produce' and external:
                    try:
                        produce_external(project_dir, hold=True)
                        # Preserve the existing product critic; never dispatch image/shorts makers.
                        step = product_review.next_product_action(project_dir)
                    except (OSError, ValueError) as exc:
                        _mark_blocked(root, entry.slug, f'Bản dựng ngoài: {exc}', report, error=exc, station="produce")
                        break
                if external and step not in {'script_review', 'product_review', 'submit_video', 'package', None}:
                    _mark_blocked(root, entry.slug, 'Bản dựng ngoài cần sửa ở nguồn và nhập revision mới; '
                                  'không giao agent sửa lời/hình/dựng trong xưởng.', report)
                    break
                if step == "produce":
                    try:
                        status = retry_status(root, project_dir, state)
                    except ValueError as exc:
                        _mark_blocked(root, entry.slug, str(exc), report, error=exc, station="runner")
                        break
                    if not status["allowed"] and not conference_ticket:
                        if status.get("retry_after"):
                            break
                        if (status['kind'] == 'validation' and not forced_step
                                and _existing_invalid_shorts_plan(deps, project_dir)):
                            # Only the repair station may run, never production. Its existing
                            # agent-retry validation hold caps repair at ONE attempt per input
                            # fingerprint, including subsequent queue scans (output edits do
                            # not reset that budget). Failed repairs retain their diagnosis.
                            step = "shorts_plan"
                        else:
                            _mark_blocked(
                                root,
                                entry.slug,
                                f"bước produce lỗi: {status['reason']}",
                                report,
                                failure=production_retry.production_incident(root, entry.slug),
                                station=step,
                            )
                            break
                    retrying_production = status["attempts"] > 0

                if (step == "produce" and not retrying_production and not conference_ticket
                        and deps.visual_review_pending(project_dir)):
                    step = "visual_review"
                    # An existing invalid plan blocks clip rendering inside visual_review.
                    # Missing plans keep the original visual-first order for new projects.
                    if not forced_step and _existing_invalid_shorts_plan(deps, project_dir):
                        step = "shorts_plan"
                elif step == "produce" and not retrying_production and not forced_step:
                    need_posts = not deps.posts_ready(project_dir)
                    need_shorts = (
                        project_distribution(project_dir) != TIKTOK_FULL_DISTRIBUTION
                        and not deps.shorts_plan_ready(project_dir)
                    )
                    need_produce = not deps.product_review_pending(project_dir)
                    if deps.parallel_branches and (need_posts or need_shorts):
                        branches_to_run: list[str] = []
                        if need_posts:
                            branches_to_run.append("posts")
                        if need_shorts:
                            branches_to_run.append("shorts_plan")
                        if need_produce:
                            branches_to_run.append("produce")
                        if len(branches_to_run) > 1:
                            if steps_taken + len(branches_to_run) > max_steps_per_topic:
                                _mark_blocked(root, entry.slug, "vượt số bước", report)
                                break
                            outcome, delta = _run_parallel_branches(
                                root,
                                deps,
                                entry,
                                project_dir,
                                report,
                                branches=tuple(branches_to_run),
                                brief_context=brief_context,
                            )
                            steps_taken += delta
                            if outcome != "ok":
                                break
                            if once:
                                return True
                            continue
                        step = branches_to_run[0]
                    elif need_posts:
                        step = "posts"
                    elif need_shorts:
                        step = "shorts_plan"
                    elif deps.product_review_pending(project_dir):
                        rev_sync, _ = _revision_root_or_error(project_dir)
                        if rev_sync is not None:
                            sync_revision_post_chapters(rev_sync)
                        try:
                            step = product_review.next_product_action(project_dir)
                        except (OSError, ValueError) as exc:
                            _mark_blocked(root, entry.slug, f"duyệt sản phẩm lỗi: {exc}", report, error=exc, station="product_review")
                            break
                        if step == "retry_auto":
                            break
                        if step == "wait_doctor":
                            with _REPORT_LOCK:
                                if entry.slug not in report.waiting_doctor:
                                    report.waiting_doctor.append(entry.slug)
                            break

                answering = False
                if step == "script_review" and not external and not station07_note:
                    # Spec 5.8: open writer questions go to the medical expert; answered ones go
                    # back to the writer before the critic reads the script.
                    try:
                        if expert.open_questions(project_dir):
                            step = "research"
                        elif expert.answered_questions(project_dir):
                            step, answering = "draft", True
                    except (OSError, TypeError, ValueError) as exc:
                        _mark_blocked(root, entry.slug, f"câu hỏi của biên kịch lỗi: {exc}", report, error=exc, station="research")
                        break
                if step == "script_review" and not external and not station07_note:
                    try:
                        if pending_change:
                            if touches_script is None:
                                touches_script = _change_touches_script(project_dir, pending_change)
                            if touches_script:
                                step = "draft"
                            elif state == WorkflowState.DRAFT_READY:
                                step = "storyboard_design"
                            else:
                                step = next_script_action(project_dir)
                        else:
                            step = next_script_action(project_dir)
                    except (OSError, ValueError) as exc:
                        _mark_blocked(root, entry.slug, f"chấm kịch bản lỗi: {exc}", report, error=exc, station="script_review")
                        break
                    if step == "retry_auto":
                        break
                    if step == "wait_doctor":
                        with _REPORT_LOCK:
                            if entry.slug not in report.waiting_doctor:
                                report.waiting_doctor.append(entry.slug)
                        break
                if (step in {"script_review", "submit_medical"}
                        and state == WorkflowState.DRAFT_READY
                        and (step == 'submit_medical' or not in_rewrite_loop(project_dir))
                        and not pending_change and not forced_step):
                    need_sb = not deps.storyboard_ready(project_dir)
                    need_vp = not deps.voice_prep_ready(project_dir)
                    from healthvideo.workflows.step_preflight import preflight

                    if need_vp and deps.voice_prep_ready is default_voice_prep_ready:
                        try:
                            if try_auto_voice_prep(project_dir, root=root) is not None:
                                need_vp = not deps.voice_prep_ready(project_dir)
                        except (OSError, TypeError, ValueError, yaml.YAMLError):
                            pass
                    vp_ready = not need_vp or not preflight(
                        "voice_prep", project_dir, allow_missing_storyboard=need_sb and deps.parallel_branches,
                    )
                    sb_ready = not need_sb or (vp_ready and not preflight("storyboard_design", project_dir))
                    if deps.parallel_branches and need_sb and need_vp and sb_ready and vp_ready:
                        if steps_taken + 2 > max_steps_per_topic:
                            _mark_blocked(root, entry.slug, "vượt số bước", report)
                            break
                        outcome, delta = _run_parallel_branches(
                            root,
                            deps,
                            entry,
                            project_dir,
                            report,
                            branches=("storyboard_design", "voice_prep"),
                            brief_context=brief_context,
                            defer_dependency_failure=step == "script_review",
                        )
                        steps_taken += delta
                        if outcome == "ok":
                            if once:
                                return True
                            continue
                        if outcome != "waiting_dependency":
                            break
                    elif need_sb and (step == "submit_medical" or (sb_ready and vp_ready)):
                        step = "storyboard_design"
                    elif need_vp and (step == "submit_medical" or (sb_ready and vp_ready)):
                        step = "voice_prep"
                if (
                    step == "draft"
                    and state == WorkflowState.EVIDENCE_READY
                    and (not deps.expert_brief_ready(project_dir) or _has_open_questions(project_dir))
                ):
                    step = "research"  # no expert brief yet or open questions: research is not finished
                if forced_step:
                    step = forced_step
                if (step == "submit_medical" and state == WorkflowState.DRAFT_READY
                        and project_distribution(project_dir) == SERIES_DISTRIBUTION
                        and not shorts_plan_ready(project_dir)):
                    step = "shorts_plan"
                rewriting = step == "draft" and state == WorkflowState.DRAFT_READY

                if steps_taken >= max_steps_per_topic:
                    _mark_blocked(root, entry.slug, "vượt số bước", report)
                    break

                log_dir = root / "topics" / "logs" / entry.slug
                result_log_path: Path | None = None
                pre_fingerprint: str | None = None
                pre_incident: incidents.Incident | None = None

                pre_script_hash: str | None = None
                invoke_meta: dict[str, Any] | None = None
                assigned_conference = bool(conference and conference.saved.get('status') == 'ready')
                if step in AGENT_STEPS:
                    if assigned_conference:
                        conference_run.begin_assignment(root, project_dir, conference)
                    used_guidance = _active_leader_guidance(root, project_dir)
                    stalled = decision.stalled_submission(root, project_dir, state, step, brief_context)
                    if stalled:
                        decision.prepare_exit(root, entry.slug, stalled)
                        _mark_blocked(root, entry.slug, stalled.reason, report, failure=stalled.incident)
                        break
                    if conference_ticket and step in {"script_review", "product_review", "visual_review"}:
                        revision_dir = resolve_project_layout(project_dir).artifact_root
                        stage = step.removesuffix("_review")
                        if review_budget.enabled(revision_dir) and decision.review_status(revision_dir, stage)["exhausted"]:
                            question_id = conference.saved.get("doctor_assignment")
                            source = "doctor" if question_id else "dev"
                            grant_id = question_id or conference.saved["ticket_id"]
                            review_budget.grant_extra_round(
                                revision_dir, stage, source=source, issue_key=conference.request.issue.issue_id,
                                grant_id=f"{source}:{grant_id}",
                            )
                    progress_before = decision.submission_fingerprint(root, project_dir, state, step, brief_context)
                    if step in {"draft", "revise_medical"}:
                        try:
                            rev_root_tmp, _ = _revision_root_or_error(project_dir)
                            if rev_root_tmp is not None and (rev_root_tmp / "script/script.yaml").is_file():
                                pre_script_hash = script_hash(project_dir)
                        except (OSError, ValueError, TypeError, yaml.YAMLError):
                            pre_script_hash = None
                    reviewing = step in {"script_review", "product_review"}
                    reviewed_hash = (
                        script_hash(project_dir)
                        if step == "script_review"
                        else product_review.render_hash(project_dir)
                        if reviewing
                        else ""
                    )
                    outcome, result_log_path, _, invoke_meta = _run_agent_invocation(
                        root,
                        deps,
                        entry,
                        project_dir,
                        report,
                        step=step,
                        review_correction=(station07_note or (conference_run.review_note(conference)
                                           if conference and not assigned_conference else '')),
                        brief_context=brief_context,
                        log_dir=log_dir,
                        rewriting=rewriting,
                        answering=answering,
                        station07_edit=(pending_edit_script[1]['context'].get('station07_question')
                                        if pending_edit_script else None),
                        station07_storyboard=bool(station07_parts),
                        defer_validation_record=True,
                    )
                    if (pending_edit_script is not None and step in {"draft", "revise_medical"}
                            and (outcome == "ok" or (invoke_meta or {}).get("charge_edit_attempt"))):
                        change_request.record_attempt(pending_edit_script[0])
                    if outcome == "rerouted":
                        steps_taken += 1
                        if once:
                            return True
                        continue
                    if outcome == "presentation_rerouted":
                        if once:
                            return True
                        break
                    if outcome != "ok":
                        break
                    prior_review = (invoke_meta or {}).get("prior_review")
                    if is_project_paused(root, entry.slug):
                        _restore_prior_review(prior_review)
                        break
                    if (step in {"revise_production", "revise_medical", "storyboard_design"}
                            and (invoke_meta or {}).get("is_fixer")
                            and (invoke_meta or {}).get("target_changed") is False):
                        fixer_reason = str((invoke_meta or {}).get("agent_reason") or "").strip()
                        if incidents.reports_scope_expansion(fixer_reason):
                            _record_deferred_fix_outcome(
                                root, entry.slug, project_dir, step, invoke_meta,
                                accepted=False, outcome="no_change", rejection=fixer_reason,
                            )
                            _escalate_no_change_to_doctor(
                                root, entry, project_dir, step, report,
                                reason=fixer_reason, log_path=result_log_path,
                                needs_scope_expansion=True,
                            )
                            break
                    pre_fingerprint = (invoke_meta or {}).get("fingerprint")
                    pre_incident = (invoke_meta or {}).get("pre_incident")
                    reused_review = (invoke_meta or {}).get("reused_review")
                    if reused_review is not None:
                        if external:
                            try:
                                if step == "script_review":
                                    external_script_review.require_passed_review(project_dir)
                                else:
                                    product_review.require_passed_review(project_dir)
                            except (OSError, ValueError) as exc:
                                reason = (
                                    f"{'chấm kịch bản' if step == 'script_review' else 'duyệt sản phẩm'} lỗi: {exc}"
                                )
                                _record_outcome(report, entry.slug, "submission_rejected")
                                if pre_incident is not None:
                                    incidents._record_attempt_at(
                                        root, entry.slug, pre_incident, "failed", production_retry._now()
                                    )
                                _mark_blocked(root, entry.slug, reason, report, error=exc, station=step)
                                break
                        if not reused_review.get("passed"):
                            if pre_incident is not None:
                                incidents._record_attempt_at(
                                    root, entry.slug, pre_incident, "failed", production_retry._now()
                                )
                            _mark_blocked(
                                root,
                                entry.slug,
                                f"bước {step}: tái sử dụng kết quả đánh giá cùng hash (chưa đạt)",
                                report,
                            )
                            break
                        if pre_incident is not None:
                            incidents._record_attempt_at(
                                root, entry.slug, pre_incident, "submitted", production_retry._now()
                            )
                        with _topic_lock(entry.slug):
                            clear_agent_retry(root, entry.slug, step)
                            clear_model_resume(root, entry.slug)
                        _mark_advanced(root, entry.slug, report)
                        if once:
                            return True
                        if deps.read_state(project_dir) != state:
                            continue
                        break
                    if reviewing:
                        record = (record_review if step == "script_review"
                                  else product_review.record_review)
                        try:
                            event_id = (invoke_meta or {}).get('review_event_id')
                            try:
                                if (invoke_meta or {}).get('untouched_prior_review'):
                                    raise ValueError(
                                        f'Agent chưa ghi báo cáo mới tại reviews/{step.replace("_", "-")}.yaml.'
                                    )
                                record(project_dir, reviewed_hash,
                                       **({'event_id': event_id} if event_id else {}))
                            except ValueError as exc:
                                correction = (
                                    f'Báo cáo vừa nộp bị từ chối khi kiểm: {exc}. '
                                    'Chỉ sửa file báo cáo cho hợp lệ; giữ nguyên nhận định, điểm và lỗi đã ghi; '
                                    'không sửa file nào khác.'
                                )
                                pre_fingerprint = agent_fingerprint(root, project_dir, step, brief_context)
                                outcome, result_log_path, _, invoke_meta = _run_agent_invocation(
                                    root, deps, entry, project_dir, report,
                                    step=step, brief_context=brief_context + '\n\n' + correction,
                                    log_dir=log_dir, rewriting=rewriting, answering=answering,
                                    defer_validation_record=True, mark_blocked_on_failure=False,
                                    review_correction=correction,
                                )
                                if outcome == "rerouted":
                                    steps_taken += 1
                                    if once:
                                        return True
                                    continue
                                pre_fingerprint = (invoke_meta or {}).get('fingerprint', pre_fingerprint)
                                pre_incident = (invoke_meta or {}).get('pre_incident', pre_incident)
                                if outcome in {"paused", "waiting", "waiting_model"} or is_project_paused(root, entry.slug):
                                    _restore_prior_review(prior_review)
                                    break
                                if outcome != 'ok':
                                    raise ValueError((invoke_meta or {}).get('error') or outcome) from exc
                                if (invoke_meta or {}).get('untouched_prior_review'):
                                    raise ValueError(
                                        f'Agent chưa ghi báo cáo mới tại reviews/{step.replace("_", "-")}.yaml.'
                                    ) from exc
                                event_id = (invoke_meta or {}).get('review_event_id')
                                record(project_dir, reviewed_hash,
                                       **({'event_id': event_id} if event_id else {}))
                            if external:
                                if step == 'script_review':
                                    external_script_review.require_passed_review(project_dir)
                                else:
                                    product_review.require_passed_review(project_dir)
                        except (OSError, ValueError) as exc:
                            _restore_prior_review(prior_review)
                            reason = (
                                f"{'chấm kịch bản' if step == 'script_review' else 'duyệt sản phẩm'} lỗi: {exc}"
                            )
                            _record_agent_validation_failure(
                                root,
                                entry.slug,
                                project_dir,
                                step,
                                brief_context,
                                pre_fingerprint,
                                reason,
                            )
                            _record_outcome(report, entry.slug, "submission_rejected")
                            if pre_incident is not None:
                                incidents._record_attempt_at(
                                    root, entry.slug, pre_incident, "failed", production_retry._now()
                                )
                            _mark_blocked(
                                root,
                                entry.slug,
                                reason,
                                report,
                                log_path=result_log_path,
                            )
                            break
                    if step == "revise_product":
                        remaining_assets = (invoke_meta or {}).get("remaining_asset_scenes")
                        target_changed = (invoke_meta or {}).get("target_changed", True)
                        agent_reason = str((invoke_meta or {}).get("agent_reason") or "").strip()
                        if remaining_assets is not None or not target_changed:
                            from healthvideo.workflows import storyboard_design
                            from healthvideo.workflows.gate_review import (
                                presentation_warning_only,
                            )

                            try:
                                layout = (
                                    resolve_project_layout(project_dir)
                                    if (project_dir / "project.yaml").is_file()
                                    else None
                                )
                            except (OSError, TypeError, ValueError, yaml.YAMLError):
                                layout = None
                            finding = (
                                storyboard_design.r5_presentation_incident(
                                    layout.artifact_root, project_dir=project_dir, blocking_only=True,
                                )
                                if layout is not None
                                else None
                            )
                            repair = holds.read_repair(holds.path_for(root, entry.slug))
                            origin = incidents.incident_by_key(root, entry.slug, repair.get("incident_key", ""))
                            warning_assignment = (
                                origin is not None and presentation_warning_only(origin)
                                or bool(used_guidance and used_guidance.get("source") == "leader-repair"
                                        and not used_guidance.get("question_id"))
                            )
                            if finding and warning_assignment and presentation_warning_only(finding):
                                if remaining_assets is not None:
                                    auto_resolution.release_presentation_warning(root, entry.slug, finding)
                                    reroute = "presentation_warning"
                                else:
                                    from healthvideo.workflows.repair_service import (
                                        reroute_r5_presentation_after_revise_product,
                                    )

                                    reroute = reroute_r5_presentation_after_revise_product(
                                        root, entry.slug, project_dir, finding,
                                    )
                                if reroute == "presentation_warning":
                                    _leader_guidance_path(root, entry.slug).unlink(missing_ok=True)
                                _mark_advanced(root, entry.slug, report)
                                break
                        if remaining_assets is not None:
                            from healthvideo.workflows.repair_service import (
                                ask_after_existing_asset_repair,
                            )

                            reason = (
                                "Thợ sửa chưa đổi asset hoặc thành phần hình ở các cảnh này."
                                if remaining_assets else "Không xác định được phạm vi thay hình để kiểm tra kết quả."
                            )
                            fix_outcome: Literal["no_change", "rejected"] = (
                                "no_change" if not target_changed else "rejected"
                            )
                            fix_reason = (agent_reason or reason) if not target_changed else reason
                            _record_deferred_fix_outcome(
                                root, entry.slug, project_dir, step, invoke_meta,
                                accepted=False, outcome=fix_outcome, rejection=fix_reason,
                            )
                            if ask_after_existing_asset_repair(
                                root, entry.slug, used_guidance, fix_reason, scenes=remaining_assets,
                            ):
                                break
                            if doctor_questions.open_question(root, entry.slug):
                                break
                            revision_id = _active_revision_id(project_dir)
                            failure = incidents.Incident(
                                revision_id,
                                step,
                                incidents.AGENT_LOOP_CODE,
                                _step_default_target(step),
                                canonical_json_hash(["no_visual_change", revision_id, step, fix_reason]),
                                "doctor_decision",
                                fix_reason,
                                evidence=(str(result_log_path),) if result_log_path else (),
                                details={
                                    "loop_kind": "no_change",
                                    "needs_scope_expansion": incidents.reports_scope_expansion(fix_reason),
                                    "agent_reason": fix_reason,
                                    "needs_asset": True,
                                },
                            )
                            _escalate_no_change_to_doctor(
                                root, entry, project_dir, step, report,
                                reason=fix_reason, log_path=result_log_path, failure=failure,
                            )
                            break
                        if (invoke_meta or {}).get("storyboard_changed"):
                            product_review.reset_cycle_for_rebuild(
                                project_dir, reason="validated_product_repair", advance_cycle=False,
                            )
                            # Production can yield for visual review or fail. The accepted
                            # repair is already complete and must not be assigned again.
                            if pre_incident is not None:
                                incidents._record_attempt_at(
                                    root, entry.slug, pre_incident, "submitted", production_retry._now()
                                )
                                pre_incident = None
                            guidance = _active_leader_guidance(root, project_dir)
                            if guidance and guidance.get("step") == step:
                                _leader_guidance_path(root, entry.slug).unlink(missing_ok=True)
                        else:
                            from healthvideo.workflows.repair_service import (
                                ask_after_existing_asset_repair,
                            )

                            if not target_changed:
                                no_change_reason = agent_reason or "Thợ sửa không thay đổi tệp đích nào."
                                _record_deferred_fix_outcome(
                                    root, entry.slug, project_dir, step, invoke_meta,
                                    accepted=False, outcome="no_change", rejection=no_change_reason,
                                )
                                if ask_after_existing_asset_repair(
                                    root, entry.slug, used_guidance,
                                    agent_reason or "Thợ sửa chưa thay được hình ở các cảnh được giao.",
                                ):
                                    break
                                if incidents.reports_scope_expansion(agent_reason):
                                    _escalate_no_change_to_doctor(
                                        root, entry, project_dir, step, report,
                                        reason=agent_reason, log_path=result_log_path,
                                        needs_scope_expansion=True,
                                    )
                                    break
                                loop = decision.agent_loop_action(
                                    root, entry.slug, _active_revision_id(project_dir), step,
                                )
                                if loop is not None:
                                    if loop.step == "ask_about_agent_loop":
                                        _escalate_no_change_to_doctor(
                                            root, entry, project_dir, step, report,
                                            reason=loop.reason, log_path=result_log_path,
                                            failure=loop.incident,
                                        )
                                    else:
                                        exit_action = decision.prepare_exit(root, entry.slug, loop)
                                        _mark_blocked(
                                            root, entry.slug, exit_action.reason, report,
                                            log_path=result_log_path, failure=exit_action.incident,
                                        )
                                    break
                            elif ask_after_existing_asset_repair(
                                root, entry.slug, used_guidance, "Thợ sửa chưa thay được hình ở các cảnh được giao.",
                            ):
                                break
                            product_review.mark_fix_attempted(project_dir)
                        with _topic_lock(entry.slug):
                            clear_agent_retry(root, entry.slug, step)
                            clear_model_resume(root, entry.slug)
                        if target_changed:
                            _record_deferred_fix_outcome(
                                root, entry.slug, project_dir, step, invoke_meta, accepted=True,
                            )
                        from healthvideo.workflows import (
                            storyboard_design as storyboard_design_mod,
                        )

                        rev_root = (
                            resolve_project_layout(project_dir).artifact_root
                            if (project_dir / "project.yaml").is_file()
                            else None
                        )
                        remaining_r5 = (
                            storyboard_design_mod.r5_presentation_incident(
                                rev_root, project_dir=project_dir, blocking_only=True,
                            )
                            if rev_root is not None
                            else None
                        )
                        from healthvideo.workflows.gate_review import (
                            presentation_warning_only,
                        )

                        if remaining_r5 is not None and not presentation_warning_only(remaining_r5):
                            active_guide = _active_leader_guidance(root, project_dir)
                            if not target_changed and active_guide and active_guide.get("step") == "revise_product":
                                break
                            from healthvideo.workflows.repair_service import (
                                reroute_r5_presentation_after_revise_product,
                            )

                            reroute_outcome = reroute_r5_presentation_after_revise_product(
                                root, entry.slug, project_dir, remaining_r5,
                            )
                            if reroute_outcome == "retry_requested":
                                _mark_advanced(root, entry.slug, report)
                                if once:
                                    return True
                            else:
                                _mark_blocked(
                                    root,
                                    entry.slug,
                                    f"sau revise_product vẫn còn lỗi trình bày R5: {remaining_r5.message}",
                                    report,
                                    log_path=result_log_path,
                                    failure=remaining_r5,
                                    station="produce",
                                )
                            break
                        unchanged = product_review.unchanged_review_incident(project_dir, station=step)
                        if unchanged is not None:
                            # FX.19: a repair turn that left the failed product as it was goes back to
                            # its owner. Re-rendering would only lead to the same Station 12 round.
                            _mark_blocked(root, entry.slug, unchanged.message, report,
                                          log_path=result_log_path, failure=unchanged, station=step)
                            break
                        ok, err, prod_exc = _execute_produce(root, deps, entry, project_dir, report)
                        if ok is None:
                            if pre_incident is not None:
                                incidents._record_attempt_at(
                                    root, entry.slug, pre_incident, "submitted", production_retry._now()
                                )
                            if assigned_conference:
                                conference_run.finish_assignment(root, conference)
                            break
                        if not ok:
                            detail = str(prod_exc) if prod_exc is not None else err
                            _mark_blocked(root, entry.slug, f"dựng lại sau sửa lỗi: {detail}", report,
                                          failure=production_retry.production_incident(root, entry.slug),
                                          error=prod_exc, station="produce")
                            break
                    if step == "visual_review":
                        # Python validates the report, bounds regeneration and renders the
                        # chosen candidate/fallback before it can enter the physician gate.
                        try:
                            status = retry_status(
                                root, project_dir, deps.read_state(project_dir)
                            )
                        except ValueError as exc:
                            _mark_blocked(root, entry.slug, str(exc), report, error=exc, station="runner")
                            break
                        if not status["allowed"]:
                            if status["retry_after"]:
                                if pre_incident is not None:
                                    incidents._record_attempt_at(
                                        root, entry.slug, pre_incident, "submitted", production_retry._now()
                                    )
                                with _topic_lock(entry.slug):
                                    clear_agent_retry(root, entry.slug, step)
                                    clear_model_resume(root, entry.slug)
                                break
                            _mark_blocked(
                                root,
                                entry.slug,
                                f"visual_review lỗi: {status['reason']}",
                                report,
                                failure=production_retry.production_incident(root, entry.slug),
                                station=step,
                            )
                            break
                        ok, err, prod_exc = _execute_produce(root, deps, entry, project_dir, report)
                        if ok is None:
                            if pre_incident is not None:
                                incidents._record_attempt_at(
                                    root, entry.slug, pre_incident, "submitted", production_retry._now()
                                )
                            with _topic_lock(entry.slug):
                                clear_agent_retry(root, entry.slug, step)
                                clear_model_resume(root, entry.slug)
                            break
                        if not ok:
                            if prior_review is not None:
                                rev_root = resolve_project_layout(project_dir).artifact_root
                                candidates_path = rev_root / visual_review.CANDIDATES
                                if (not candidates_path.is_file()
                                        or visual_review.unprocessed_report(
                                            rev_root, read_yaml(candidates_path),
                                        ) is not None):
                                    _restore_prior_review(prior_review)
                            reason = f"visual_review lỗi: {err}"
                            production_failure = production_retry.production_incident(root, entry.slug)
                            if production_failure is not None and production_failure.klass == "deterministic_data":
                                _record_agent_validation_failure(
                                    root,
                                    entry.slug,
                                    project_dir,
                                    step,
                                    brief_context,
                                    pre_fingerprint,
                                    reason,
                                    failure=production_failure,
                                )
                            elif prod_exc is not None:
                                with _topic_lock(entry.slug):
                                    clear_agent_retry(root, entry.slug, step)
                                    clear_model_resume(root, entry.slug)
                            _mark_blocked(root, entry.slug, reason, report,
                                          failure=production_failure,
                                          error=prod_exc, station=step)
                            break
                elif step in deps.python_steps:
                    if step == "produce":
                        ok, err, _ = _execute_produce(
                            root, deps, entry, project_dir, report, ticket_incident=conference_ticket,
                        )
                        if not ok:
                            if ok is False and err:
                                _mark_blocked(root, entry.slug, f"bước {step} lỗi: {err}", report,
                                              failure=production_retry.production_incident(root, entry.slug),
                                              station=step)
                            break
                    else:
                        ok, err, fail_inc = _execute_python_step(
                            root, deps, entry, project_dir, report, step,
                        )
                        if not ok:
                            if ok is False and err:
                                _mark_blocked(
                                    root,
                                    entry.slug,
                                    f"bước {step} lỗi: {err}",
                                    report,
                                    failure=fail_inc,
                                    station=step,
                                )
                            break
                else:
                    _mark_blocked(
                        root,
                        entry.slug,
                        f"không tìm thấy bước xử lý cho {step}",
                        report,
                    )
                    break

                steps_taken += 1
                new_state = deps.read_state(project_dir)
                blocked_note = (
                    expert.blocked_reason(project_dir)
                    if step in {"research", "revise_medical"}
                    else None
                )
                if blocked_note and (
                    new_state == state or new_state == WorkflowState.RESEARCH_IN_PROGRESS
                ):
                    _record_deferred_fix_outcome(
                        root, entry.slug, project_dir, step, invoke_meta,
                        accepted=False, rejection=blocked_note,
                    )
                    _record_outcome(report, entry.slug, "blocked_with_reason")
                    blocked_inc = incidents.Incident(
                        revision=_active_revision_id(project_dir),
                        station=step,
                        code="agent.blocked_with_reason",
                        target=_step_default_target(step),
                        input_hash=pre_fingerprint or agent_fingerprint(root, project_dir, step, brief_context),
                        klass="content_quality",
                        message=blocked_note,
                        evidence=(expert.BLOCKED_REASON,),
                    )
                    incidents._record_attempt_at(
                        root, entry.slug, blocked_inc, "blocked_with_reason", production_retry._now()
                    )
                    _mark_blocked(
                        root,
                        entry.slug,
                        f"bước {step} dừng có lý do: {blocked_note}",
                        report,
                        log_path=result_log_path,
                        failure=blocked_inc,
                    )
                    break
                if step in {"visual_review", "script_review", "product_review", "revise_product"}:
                    if pre_incident is not None:
                        incidents._record_attempt_at(
                            root, entry.slug, pre_incident, "submitted", production_retry._now()
                        )
                    _record_outcome(report, entry.slug, "submitted")
                    _mark_advanced(root, entry.slug, report)
                elif rewriting:
                    unused = _unused_answers(project_dir)
                    if unused:
                        _record_agent_validation_failure(
                            root, entry.slug, project_dir, step, brief_context, pre_fingerprint, unused
                        )
                        _record_deferred_fix_outcome(
                            root, entry.slug, project_dir, step, invoke_meta,
                            accepted=False, rejection=unused,
                        )
                        _record_outcome(report, entry.slug, "submission_rejected")
                        if pre_incident is not None:
                            incidents._record_attempt_at(
                                root, entry.slug, pre_incident, "failed", production_retry._now()
                            )
                        _mark_blocked(root, entry.slug, unused, report, log_path=result_log_path, station=step)
                        break
                    try:
                        rewrite_action = "script_review" if assigned_conference else next_script_action(project_dir)
                    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
                        reason = f"agent không sửa kịch bản theo nhận xét biên tập: {_sanitize_reason(exc)}"
                        failure = _record_agent_validation_failure(
                            root, entry.slug, project_dir, step, brief_context, pre_fingerprint, reason
                        )
                        _record_deferred_fix_outcome(
                            root, entry.slug, project_dir, step, invoke_meta,
                            accepted=False, rejection=reason,
                        )
                        _record_outcome(report, entry.slug, "submission_rejected")
                        if pre_incident is not None:
                            incidents._record_attempt_at(
                                root, entry.slug, pre_incident, "failed", production_retry._now()
                            )
                        _mark_blocked(root, entry.slug, reason, report, log_path=result_log_path, failure=failure)
                        break
                    if rewrite_action in {"wait_doctor", "retry_auto"}:
                        if pre_incident is not None:
                            incidents._record_attempt_at(
                                root, entry.slug, pre_incident, "submitted", production_retry._now()
                            )
                        _record_deferred_fix_outcome(
                            root, entry.slug, project_dir, step, invoke_meta, accepted=True,
                        )
                        _record_outcome(report, entry.slug, "submitted")
                        if rewrite_action == "wait_doctor":
                            with _REPORT_LOCK:
                                if entry.slug not in report.waiting_doctor:
                                    report.waiting_doctor.append(entry.slug)
                        break
                    if rewrite_action == "draft":
                        unchanged_script = (
                            pre_script_hash is not None
                            and script_hash(project_dir) == pre_script_hash
                        )
                        keep_requested = (
                            unchanged_script
                            and (
                                (
                                    pending_edit_script is not None
                                    and not _request_mentions_script_lines(
                                        project_dir, pending_change or ""
                                    )
                                )
                                or _instructed_keep_script(
                                    root, deps, entry, project_dir, pending_change
                                )
                            )
                        )
                        if keep_requested:
                            if pending_edit_script is not None:
                                change_request.mark_applied(project_dir, outcome="no_script_change",
                                                            request_path=pending_edit_script[0])
                                reset_for_doctor_guidance(
                                    project_dir,
                                    str(pending_edit_script[0]),
                                    require_script_rewrite=False,
                                )
                            if pre_incident is not None:
                                incidents._record_attempt_at(
                                    root, entry.slug, pre_incident, "submitted", production_retry._now()
                                )
                            _record_deferred_fix_outcome(
                                root, entry.slug, project_dir, step, invoke_meta, accepted=True,
                            )
                            _record_outcome(report, entry.slug, "submitted")
                            with _topic_lock(entry.slug):
                                clear_agent_retry(root, entry.slug, "draft")
                                clear_model_resume(root, entry.slug)
                            _mark_advanced(root, entry.slug, report)
                            if pending_edit_script is None:
                                if once:
                                    return True
                                break
                        else:
                            rev_root, _ = _revision_root_or_error(project_dir)
                            detail = _diagnose_script_error(rev_root) if rev_root is not None else None
                            reason = (
                                f"agent không sửa kịch bản theo nhận xét biên tập: {detail}"
                                if detail
                                else "agent không sửa kịch bản theo nhận xét biên tập (script/script.yaml chưa thay đổi sau phê bình)"
                            )
                            _record_agent_validation_failure(
                                root, entry.slug, project_dir, step, brief_context, pre_fingerprint, reason
                            )
                            _record_deferred_fix_outcome(
                                root, entry.slug, project_dir, step, invoke_meta,
                                accepted=False, rejection=reason,
                            )
                            _record_outcome(report, entry.slug, "submission_rejected")
                            if pre_incident is not None:
                                incidents._record_attempt_at(
                                    root, entry.slug, pre_incident, "failed", production_retry._now()
                                )
                            _mark_blocked(
                                root,
                                entry.slug,
                                reason,
                                report,
                                log_path=result_log_path,
                            )
                            break
                    else:
                        if pre_incident is not None:
                            incidents._record_attempt_at(
                                root, entry.slug, pre_incident, "submitted", production_retry._now()
                            )
                        _record_deferred_fix_outcome(
                            root, entry.slug, project_dir, step, invoke_meta, accepted=True,
                        )
                        _record_outcome(report, entry.slug, "submitted")
                        _mark_advanced(root, entry.slug, report)
                elif step in {"posts", "storyboard_design", "voice_prep", "shorts_plan"}:
                    if step == "posts":
                        rev_posts, _ = _revision_root_or_error(project_dir)
                        if rev_posts is not None:
                            sync_revision_post_chapters(rev_posts)
                    nonstate_failure = _validate_nonstate_agent_step(deps, project_dir, step)
                    if not nonstate_failure and station07_parts:
                        still_open = [
                            path.stem for path, before in station07_parts.items()
                            if (after := _station07_part(path)) is None or after == before
                        ]
                        if still_open:
                            nonstate_failure = incidents.Incident(
                                station07.incident.revision, step, "agent.validation.storyboard_parts",
                                incidents.Target(file="storyboard/parts", scene=still_open[0]),
                                pre_fingerprint or "", "deterministic_data",
                                f"Trạm 07: part chưa sửa: {', '.join(still_open)}",
                            )
                    if nonstate_failure is not None:
                        nonstate_problem = nonstate_failure.message
                        failure = _record_agent_validation_failure(
                            root,
                            entry.slug,
                            project_dir,
                            step,
                            brief_context,
                            pre_fingerprint,
                            nonstate_problem,
                            failure=nonstate_failure,
                            log_path=result_log_path,
                        )
                        _record_deferred_fix_outcome(
                            root, entry.slug, project_dir, step, invoke_meta,
                            accepted=False, rejection=nonstate_problem,
                        )
                        _record_outcome(report, entry.slug, "submission_rejected")
                        if pre_incident is not None:
                            incidents._record_attempt_at(
                                root, entry.slug, pre_incident, "failed", production_retry._now()
                            )
                        _mark_blocked(
                            root,
                            entry.slug,
                            nonstate_problem,
                            report,
                            log_path=result_log_path,
                            failure=failure,
                        )
                        break
                    if pre_incident is not None:
                        incidents._record_attempt_at(
                            root, entry.slug, pre_incident, "submitted", production_retry._now()
                        )
                    _record_deferred_fix_outcome(
                        root, entry.slug, project_dir, step, invoke_meta, accepted=True,
                    )
                    if station07_parts:
                        # The accepted scene/issue pairs are also the resume checkpoint.
                        for scene, codes in station07.pending_scenes.items():
                            record_fix_attempt(
                                root, entry.slug, revision=station07.incident.revision,
                                step=step, owner_role="storyboard_director",
                                scenes=[scene], issues=sorted(codes), outcome="accepted",
                            )
                    _record_outcome(report, entry.slug, "submitted")
                    _mark_advanced(root, entry.slug, report)
                elif step == "research" and (
                    state in {
                        WorkflowState.DRAFT_READY,
                        WorkflowState.EVIDENCE_READY,
                        WorkflowState.NEEDS_MEDICAL_REVISION,
                    }
                    or new_state == WorkflowState.EVIDENCE_READY
                ):
                    problem = _expert_unfinished(project_dir, deps, state)
                    if problem:
                        failure = _record_agent_validation_failure(
                            root, entry.slug, project_dir, step, brief_context, pre_fingerprint, problem
                        )
                        _record_outcome(report, entry.slug, "submission_rejected")
                        if pre_incident is not None:
                            incidents._record_attempt_at(
                                root, entry.slug, pre_incident, "failed", production_retry._now()
                            )
                        _mark_blocked(root, entry.slug, problem, report, log_path=result_log_path, failure=failure)
                        break
                    if pre_incident is not None:
                        incidents._record_attempt_at(
                            root, entry.slug, pre_incident, "submitted", production_retry._now()
                        )
                    _record_outcome(report, entry.slug, "submitted")
                    _mark_advanced(root, entry.slug, report)
                else:
                    if step in AGENT_STEPS and new_state == state:
                        unchanged_keep = (
                            step in {"draft", "revise_medical"}
                            and pre_script_hash is not None
                            and script_hash(project_dir) == pre_script_hash
                            and _instructed_keep_script(
                                root, deps, entry, project_dir, pending_change
                            )
                        )
                        if unchanged_keep:
                            if pending_edit_script is not None:
                                change_request.mark_applied(project_dir, outcome="no_script_change",
                                                            request_path=pending_edit_script[0])
                            if pre_incident is not None:
                                incidents._record_attempt_at(
                                    root, entry.slug, pre_incident, "submitted", production_retry._now()
                                )
                            _record_deferred_fix_outcome(
                                root, entry.slug, project_dir, step, invoke_meta, accepted=True,
                            )
                            _record_outcome(report, entry.slug, "submitted")
                            with _topic_lock(entry.slug):
                                clear_agent_retry(root, entry.slug, step)
                                clear_model_resume(root, entry.slug)
                            _mark_advanced(root, entry.slug, report)
                            if once:
                                return True
                            break
                        reason = _diagnose_unchanged_state(deps, project_dir, step, state)
                        failure = incidents.Incident(
                            _active_revision_id(project_dir), step, "agent.no_state_change",
                            _step_default_target(step), pre_fingerprint or "", "deterministic_data", reason,
                        )
                        _record_agent_validation_failure(
                            root, entry.slug, project_dir, step, brief_context, pre_fingerprint, reason,
                            failure=failure,
                        )
                        _record_deferred_fix_outcome(
                            root, entry.slug, project_dir, step, invoke_meta,
                            accepted=False, rejection=reason,
                        )
                        _record_outcome(report, entry.slug, "submission_rejected")
                        if pre_incident is not None:
                            incidents._record_attempt_at(
                                root, entry.slug, pre_incident, "failed", production_retry._now()
                            )
                        _mark_blocked(
                            root,
                            entry.slug,
                            reason,
                            report,
                            log_path=result_log_path,
                            failure=failure,
                        )
                        break
                    if step in AGENT_STEPS and pre_incident is not None:
                        incidents._record_attempt_at(
                            root, entry.slug, pre_incident, "submitted", production_retry._now()
                        )
                    if step in AGENT_STEPS:
                        _record_deferred_fix_outcome(
                            root, entry.slug, project_dir, step, invoke_meta, accepted=True,
                        )
                        _record_outcome(report, entry.slug, "submitted")
                    if new_state != state:
                        _mark_advanced(root, entry.slug, report)

                if (
                    request_path is not None
                    and (station07 is None or station07.step == "draft")
                    and step in {'draft', 'storyboard_design', 'revise_medical', 'revise_production'}
                    and new_state != WorkflowState.RESEARCH_IN_PROGRESS
                    and (new_state != state or rewriting or step == 'storyboard_design')
                ):
                    chat.completed(root, entry.slug, project_dir, request_path=request_path)

                if step in AGENT_STEPS:
                    guidance_path = _leader_guidance_path(root, entry.slug)
                    if guidance_path.is_file():
                        active_guidance = used_guidance
                        keep_review = (active_guidance and active_guidance.get("step") == "product_review"
                                       and active_guidance.get("source") == "doctor-review-retry"
                                       and step == "visual_review")
                        if (active_guidance and not keep_review and read_yaml(guidance_path) == active_guidance
                                and (active_guidance.get("step") == step or new_state != state)):
                            guidance_path.unlink(missing_ok=True)
                    with _topic_lock(entry.slug):
                        clear_agent_retry(root, entry.slug, step)
                        clear_model_resume(root, entry.slug)
                    decision.record_submission(
                        root, project_dir, step, progress_before,
                        decision.submission_fingerprint(root, project_dir, new_state, step, brief_context),
                    )

                if assigned_conference:
                    conference_run.finish_assignment(root, conference)
                if once:
                    return True

    return False


@contextmanager
def _production_running(root: Path, slug: str) -> Iterator[None]:
    """Expose actual production work, including work nested after an agent step."""
    path = root / "topics" / "logs" / slug / ".production-running"
    write_text_atomic(path, json.dumps({"pid": os.getpid(),
                                       "process_token": process_token(os.getpid()),
                                       "started_at": datetime.now(UTC).isoformat()}))
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


def run_queue(
    root: Path,
    deps: RunDeps,
    *,
    once: bool = False,
    max_steps_per_topic: int = 20,
    max_parallel_topics: int = 1,
) -> RunReport:
    """Isolate project, artifact and tool errors without swallowing interrupts."""
    report = RunReport()
    if app_update.update_pending(root):
        return report
    from healthvideo.workflows import auto_resolution, repair_service

    repair_service.sweep_review_budget_tickets(root, escalate=False)
    repair_service.reconcile_delegated_dev_tickets(root)
    auto_resolution.recover_blocked_video_gates(root)
    entries = load_queue(root)

    def _run_entry(entry: QueueEntry) -> bool:
        try:
            return _run_topic(
                root, deps, entry, report, once=once, max_steps_per_topic=max_steps_per_topic
            )
        except Exception as exc:  # noqa: BLE001 — a corrupt topic cannot stop the next one
            log = root / "topics" / "logs" / entry.slug / "runner-error.log"
            reason = _sanitize_reason(exc)
            write_text_atomic(log, f"{datetime.now(UTC).isoformat()} {reason}\n")
            _mark_blocked(root, entry.slug, f"lỗi xử lý chủ đề: {reason}", report, log_path=log, error=exc)
            return False

    try:
        if max_parallel_topics > 1 and not once:
            def dispatch_signature(entry: QueueEntry) -> tuple:
                logs = root / 'topics/logs' / entry.slug
                paths = [root / 'projects' / entry.slug / 'project.yaml']
                paths.extend(logs / name for name in (
                    'leader-guidance.yaml', PAUSED_FILE,
                    doctor_questions.QUESTION_FILE,
                ))
                contents = []
                for path in paths:
                    try:
                        contents.append(path.read_bytes())
                    except FileNotFoundError:
                        contents.append(None)
                quota_until = waiting_until(root, entry.slug)
                quota_waiting = quota_until is not None and quota_until > datetime.now(UTC)
                return (entry.model_dump_json(), *contents, holds.change_token(holds.path_for(root, entry.slug)),
                        tuple(retry_deadlines(root, entry.slug)), quota_waiting)

            def run_and_snapshot(entry: QueueEntry) -> tuple:
                _run_entry(entry)
                return dispatch_signature(entry)

            with ThreadPoolExecutor(max_workers=max_parallel_topics) as pool:
                pending = {}
                completed = {}
                while True:
                    active = set(pending.values())
                    if not app_update.update_pending(root):
                        for entry in entries:
                            if app_update.update_pending(root):
                                break
                            if entry.slug in active:
                                continue
                            if completed.get(entry.slug) == dispatch_signature(entry):
                                continue
                            # A fresh retry replaces the previous blocked/gate summary.
                            with _REPORT_LOCK:
                                for items in (report.blocked, report.at_gate, report.waiting_model, report.waiting_doctor):
                                    if entry.slug in items:
                                        items.remove(entry.slug)
                            pending[pool.submit(run_and_snapshot, entry)] = entry.slug
                            active.add(entry.slug)
                    if not pending:
                        break
                    finished, _ = wait(pending, timeout=1, return_when=FIRST_COMPLETED)
                    for future in finished:
                        completed[pending.pop(future)] = future.result()
                    entries = load_queue(root)
            return report

        for entry in entries:
            if app_update.update_pending(root):
                break
            if _run_entry(entry) and once:
                break
        return report
    finally:
        repair_service.reconcile_closed_ticket_holds(root)


def _presentation_approval_error(
    revision_root: Path,
    *,
    allowed_scenes: set[str] | None = None,
) -> str | None:
    """Return a concise medical-gate error if presentation drift breaks invariants or core locks."""
    approval_path = revision_root / MEDICAL_APPROVAL_ARTIFACT
    if not approval_path.is_file():
        return None
    try:
        record = GateApprovalRecord.model_validate(read_yaml(approval_path))
        drift = product_review.verify_presentation_approval_drift(
            revision_root, record, allowed_scenes=allowed_scenes,
        )
        if drift["status"] == "core_mismatch":
            drifted = list(drift["mismatched_files"])
            return (
                f"tệp khóa cổng y khoa đã lệch hash so với {MEDICAL_APPROVAL_ARTIFACT}: "
                + ", ".join(drifted[:5])
            )
        if drift["status"] == "invariant_failed":
            return (
                f"tệp khóa cổng y khoa đã lệch hash so với {MEDICAL_APPROVAL_ARTIFACT}: "
                + _sanitize_reason(ValueError(str(drift.get("reason") or "")))
            )
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        return f"{MEDICAL_APPROVAL_ARTIFACT} chưa hợp lệ: {_sanitize_reason(exc)}"
    return None


def validate_step_outputs(root: Path, slug: str, step: str) -> list[str]:
    """Read-only validation of current artifacts for ``step`` using runner's validators."""
    if step not in AGENT_STEPS:
        raise ValueError(f"Bước không hợp lệ: {step!r}")
    project_dir = root / "projects" / slug
    revision_root, root_err = _revision_root_or_error(project_dir)
    if revision_root is None:
        return [root_err or "thiếu project.yaml"]
    errors: list[str] = []
    try:
        _validate_agent_step_files(project_dir, step)
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        errors.append(f"tệp đầu ra bước {step} chưa hợp lệ: {_sanitize_reason(exc)}")
    if step == "draft":
        if err := _diagnose_script_error(revision_root):
            errors.append(err)
    elif step == "revise_medical":
        if err := _diagnose_script_error(revision_root):
            errors.append(err)
        if (revision_root / "storyboard" / "storyboard.yaml").is_file() and (
            err := storyboard_validation_error(project_dir)
        ):
            errors.append(err)
        if (revision_root / VOICE_PREP_ARTIFACT).is_file() and (
            err := _voice_prep_validation_problem(project_dir)
        ):
            errors.append(err)
        if (revision_root / rework.PLAN).is_file():
            try:
                rework.check(project_dir)
            except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
                errors.append(_sanitize_reason(exc))
    elif step == "storyboard_design":
        from healthvideo.workflows import storyboard_parts

        board_file = revision_root / "storyboard" / "storyboard.yaml"
        if storyboard_parts.enabled(revision_root) and not board_file.is_file():
            for sid, (st, msg) in sorted(storyboard_parts.part_details(revision_root).items()):
                if st != "ok":
                    errors.append(f"Cảnh {sid} ({st}): {msg or 'chưa đạt'}")
        elif err := storyboard_validation_error(project_dir):
            errors.append(err)
        if (revision_root / rework.STORYBOARD_PLAN).is_file():
            try:
                plan = read_yaml(revision_root / rework.STORYBOARD_PLAN)
                if isinstance(plan, Mapping) and isinstance(plan.get("snapshot"), Mapping):
                    rework.check_storyboard(
                        project_dir,
                        {name: revision_root / name for name in plan["snapshot"]},
                        plan=dict(plan),
                    )
            except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
                errors.append(_sanitize_reason(exc))
    elif step == "voice_prep":
        if err := _voice_prep_validation_problem(project_dir):
            errors.append(err)
    elif step == "posts":
        if err := _posts_validation_problem(project_dir):
            errors.append(err)
    elif step == "shorts_plan":
        if project_distribution(project_dir) != TIKTOK_FULL_DISTRIBUTION:
            errors.extend(_readonly_shorts_plan_errors(revision_root))
    elif step in {"revise_product", "revise_production"}:
        allowed_scenes: set[str] | None = None
        if step == "revise_product":
            scenes, allows_whole = _allowed_revise_product_scope(root, project_dir)
            if not allows_whole and scenes:
                allowed_scenes = scenes
        if err := _presentation_approval_error(revision_root, allowed_scenes=allowed_scenes):
            errors.append(err)
        if (revision_root / "storyboard" / "storyboard.yaml").is_file():
            if step == "revise_product":
                sb_err = product_review.validate_revise_product_storyboard(project_dir)
                if sb_err is product_review._NO_BASELINE:
                    sb_err = storyboard_validation_error(project_dir)
            else:
                sb_err = storyboard_validation_error(project_dir)
            if sb_err:
                errors.append(str(sb_err))
        if (revision_root / POSTS_ARTIFACT).is_file() and (
            err := _posts_validation_problem(project_dir)
        ):
            errors.append(err)
        if (revision_root / VOICE_PREP_ARTIFACT).is_file() and (
            err := _voice_prep_validation_problem(project_dir)
        ):
            errors.append(err)
        if (
            step == "revise_production"
            and project_distribution(project_dir) != TIKTOK_FULL_DISTRIBUTION
            and (revision_root / SHORTS_PLAN_ARTIFACT).is_file()
        ):
            shorts_errors = _readonly_shorts_plan_errors(revision_root)
            if shorts_errors and _presentation_only_drift(revision_root):
                # step resume re-stamps the plan with the approval hashes (gate_review.resume_gate).
                shorts_errors = [item for item in shorts_errors if "revision_hash lệch" not in item]
            errors.extend(shorts_errors)
    elif step == "research":
        ledger_path = revision_root / "evidence" / "ledger.yaml"
        if not ledger_path.is_file():
            errors.append("thiếu evidence/ledger.yaml")
        else:
            try:
                ledger_raw = read_yaml(ledger_path)
                if not isinstance(ledger_raw, Mapping):
                    errors.append("evidence/ledger.yaml phải là mapping YAML")
                else:
                    for rec in ledger_raw.get("records") or []:
                        SourceRecord.model_validate(rec)
                    for cl in ledger_raw.get("claims") or []:
                        EvidenceClaim.model_validate(cl)
            except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
                errors.append(f"evidence/ledger.yaml chưa hợp lệ: {_sanitize_reason(exc)}")
        if not (revision_root / expert.EXPERT_BRIEF).is_file():
            errors.append(f"thiếu {expert.EXPERT_BRIEF}")
        explainer_path = revision_root / "explainer" / "explainer.yaml"
        if not explainer_path.is_file():
            errors.append("thiếu explainer/explainer.yaml")
        else:
            try:
                read_explainer(revision_root)
            except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
                errors.append(f"explainer/explainer.yaml chưa hợp lệ: {_sanitize_reason(exc)}")
    elif step in {"script_review", "visual_review", "product_review"}:
        report_path = revision_root / f"reviews/{step.replace('_', '-')}.yaml"
        if not report_path.is_file():
            errors.append(f"thiếu {report_path.relative_to(revision_root).as_posix()}")
        else:
            try:
                read_agent_yaml(report_path)
            except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
                errors.append(f"báo cáo {step} chưa hợp lệ: {_sanitize_reason(exc)}")
    return errors


def _presentation_only_drift(revision_root: Path) -> bool:
    approval_path = revision_root / MEDICAL_APPROVAL_ARTIFACT
    try:
        approval = GateApprovalRecord.model_validate(read_yaml(approval_path))
        drift = product_review.verify_presentation_approval_drift(revision_root, approval)
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return False
    return drift["status"] == "presentation_ok" and "storyboard/storyboard.yaml" in drift["mismatched_files"]


def _readonly_shorts_plan_errors(revision_root: Path) -> list[str]:
    plan_path = revision_root / SHORTS_PLAN_ARTIFACT
    if not plan_path.is_file():
        return [f"thiếu {SHORTS_PLAN_ARTIFACT}"]
    try:
        plan = ShortsPlan.model_validate(read_agent_yaml(plan_path))
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        return [f"{SHORTS_PLAN_ARTIFACT} chưa hợp lệ: {_sanitize_reason(exc)}"]
    script_path = revision_root / "script" / "script.yaml"
    board_path = revision_root / "storyboard" / "storyboard.yaml"
    if not script_path.is_file():
        return [f"thiếu script/script.yaml để đối chiếu {SHORTS_PLAN_ARTIFACT}"]
    if not board_path.is_file():
        return [f"thiếu storyboard/storyboard.yaml để đối chiếu {SHORTS_PLAN_ARTIFACT}"]
    try:
        expected_hash = canonical_json_hash(
            {"script": read_yaml(script_path), "storyboard": read_yaml(board_path)}
        )
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        return [f"không đọc được script/storyboard để đối chiếu {SHORTS_PLAN_ARTIFACT}: {_sanitize_reason(exc)}"]
    if plan.revision_hash != expected_hash:
        return [
            (
                f"{SHORTS_PLAN_ARTIFACT} revision_hash lệch "
                f"(trong file: {plan.revision_hash[:12]}, hiện tại: {expected_hash[:12]})"
            )
        ]
    return []
