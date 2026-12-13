"""Priority scoring (0-100) for undecided inbox topics with batch agent scoring and heuristic fallback."""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from healthvideo.agents import invoke_with_failover
from healthvideo.company import load_company, role_skill_block
from healthvideo.domain.project_v2 import ProjectManifestV2, WorkflowState
from healthvideo.domain.topic import TopicDossier
from healthvideo.storage.files import (
    canonical_json_hash,
    read_agent_yaml,
    read_yaml,
    write_yaml_atomic,
)
from healthvideo.storage.queue import load_queue
from healthvideo.workflows.project_progress import compute_project_progress

INBOX_DIR = Path("topics/inbox")
BATCH_SIZE = 10
NOVELTY_DUPLICATE_THRESHOLD = 0.45

CRITERIA_WEIGHTS: dict[str, int] = {
    "audience_demand": 25,
    "harm_prevention": 20,
    "story_hook": 15,
    "evidence_readiness": 15,
    "tiktok_fit": 10,
    "novelty_vs_projects": 10,
    "low_production_cost": 5,
}
EVIDENCE_AGENT_MAX = 12.0
EVIDENCE_PMID_DOI_BONUS = 3.0

PRIORITY_TIER_LABELS: dict[str, str] = {
    "high": "Ưu tiên cao",
    "medium": "Nên làm",
    "low": "Để sau",
}

_DIACRITIC_TRANS = str.maketrans("đĐ", "dD")
_VI_STOPWORDS: frozenset[str] = frozenset(
    {
        "bi",
        "cac",
        "can",
        "cho",
        "co",
        "cua",
        "da",
        "dang",
        "de",
        "duoc",
        "gi",
        "hay",
        "khi",
        "khong",
        "la",
        "lam",
        "mot",
        "nao",
        "nen",
        "nguoi",
        "nhu",
        "nhung",
        "o",
        "phai",
        "ra",
        "se",
        "tai",
        "theo",
        "thi",
        "trong",
        "tu",
        "va",
        "vao",
        "ve",
        "voi",
    }
)
_PMID_RE = re.compile(
    r"(?:\bPMID\s*[:#-]?\s*\d{3,9}\b|pubmed\.ncbi\.nlm\.nih\.gov/\d{3,9}\b)",
    re.IGNORECASE,
)
_DOI_RE = re.compile(r"\b10\.\d{4,9}/[-._;()/:A-Za-z0-9]+\b", re.IGNORECASE)
_HARM_KEYWORDS = (
    "nguy co",
    "nguy hiem",
    "khong bo thuoc",
    "bo thuoc",
    "doc",
    "cap cuu",
    "tu vong",
    "bien chung",
    "canh bao",
    "tai bien",
    "dot quy",
    "suy gan",
    "suy than",
    "xuat huyet",
)


class AgentCriterionScores(BaseModel):
    """Six agent-evaluated criteria on a strict 1-5 integer scale."""

    model_config = ConfigDict(extra="forbid")

    audience_demand: int = Field(ge=1, le=5)
    harm_prevention: int = Field(ge=1, le=5)
    story_hook: int = Field(ge=1, le=5)
    evidence_readiness: int = Field(ge=1, le=5)
    tiktok_fit: int = Field(ge=1, le=5)
    low_production_cost: int = Field(ge=1, le=5)


class AgentTopicRating(BaseModel):
    """Single topic rating returned by the researcher agent."""

    model_config = ConfigDict(extra="forbid")

    slug: str = Field(min_length=1)
    scores: AgentCriterionScores
    reason: str = Field(min_length=5)


class AgentBatchResponse(BaseModel):
    """Validated batch response from the researcher agent."""

    model_config = ConfigDict(extra="forbid")

    items: list[AgentTopicRating] = Field(min_length=1)


class PriorityRecord(BaseModel):
    """Sidecar priority file stored at ``topics/inbox/<slug>.priority.yaml``."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = "1.0"
    slug: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    source: Literal["agent", "heuristic"] = "agent"
    raw_scores: dict[str, int] = Field(default_factory=dict)
    criteria: dict[str, float] = Field(default_factory=dict)
    has_valid_pmid_doi: bool = False
    priority_score: float = Field(ge=0.0, le=100.0)
    priority_reason: str = ""
    scored_at: datetime
    model: str = ""
    input_hash: str = Field(min_length=1)


@dataclass(frozen=True)
class ProjectSnapshot:
    """Read-only summary of an existing project under ``projects/*/project.yaml``."""

    slug: str
    title: str
    question: str
    state: WorkflowState
    lifecycle: Literal["doing", "done", "rejected"]
    progress: dict[str, Any]


def normalize_vi_text(text: str) -> str:
    """Lowercase Vietnamese text and strip diacritics into ASCII."""
    replaced = str(text or "").translate(_DIACRITIC_TRANS)
    decomposed = unicodedata.normalize("NFKD", replaced)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


def normalize_vi_tokens(text: str) -> set[str]:
    """Tokenize diacritic-stripped Vietnamese text into meaningful alphanumeric words."""
    raw = set(re.findall(r"[a-z0-9]+", normalize_vi_text(text)))
    filtered = raw - _VI_STOPWORDS
    return filtered or raw


def jaccard_similarity(tokens_a: set[str], tokens_b: set[str]) -> float:
    """Compute Jaccard similarity between two word sets."""
    if not tokens_a or not tokens_b:
        return 0.0
    union = tokens_a | tokens_b
    if not union:
        return 0.0
    return len(tokens_a & tokens_b) / len(union)


def has_valid_pmid_doi(pmid_doi: str | None) -> bool:
    """Deterministically detect a valid PMID or DOI string without network calls."""
    if not pmid_doi:
        return False
    text = str(pmid_doi).strip()
    if not text:
        return False
    return bool(_PMID_RE.search(text) or _DOI_RE.search(text))


def dossier_scoring_payload(dossier: TopicDossier) -> dict[str, Any]:
    """Extract the exact dossier fields sent to the agent and hashed for staleness."""
    return {
        "slug": dossier.slug,
        "title": dossier.title,
        "question": dossier.question,
        "claim_or_headline": dossier.claim_or_headline,
        "source_signal": dossier.source_signal,
        "source_url": dossier.source_url,
        "pmid_doi": dossier.pmid_doi,
        "preliminary_verdict": dossier.preliminary_verdict,
        "nuance_notes": dossier.nuance_notes,
        "doctor_review_points": dossier.doctor_review_points,
        "neutral_hook": dossier.neutral_hook,
        "recommended_format": dossier.recommended_format,
        "target_seconds": dossier.target_seconds,
        "source_tab": dossier.source_tab,
    }


def dossier_input_hash(dossier: TopicDossier) -> str:
    """Stable SHA-256 hash of the dossier fields used to score priority."""
    return canonical_json_hash(dossier_scoring_payload(dossier))


def _read_project_title_question(project_dir: Path, manifest: ProjectManifestV2) -> tuple[str, str]:
    rev_topic = project_dir / "revisions" / manifest.active_revision / "topic"
    for filename in ("card.yaml", "dossier.yaml"):
        candidate = rev_topic / filename
        if candidate.is_file():
            try:
                data = read_yaml(candidate)
            except (OSError, TypeError, ValueError, yaml.YAMLError):
                continue
            title = str(data.get("title") or "").strip()
            question = str(data.get("question") or "").strip()
            if title or question:
                return title or manifest.slug, question
    return manifest.slug, ""


def scan_projects(root: Path) -> dict[str, ProjectSnapshot]:
    """Read all valid projects using ``ProjectManifestV2`` and ``compute_project_progress``."""
    projects_dir = root / "projects"
    if not projects_dir.is_dir():
        return {}
    snapshots: dict[str, ProjectSnapshot] = {}
    for project_yaml in sorted(projects_dir.glob("*/project.yaml")):
        project_dir = project_yaml.parent
        try:
            manifest = ProjectManifestV2.model_validate(read_yaml(project_yaml))
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            continue
        progress = compute_project_progress(root, project_dir, manifest)
        if progress.get("status") == "done":
            lifecycle: Literal["doing", "done", "rejected"] = "done"
        elif manifest.state is WorkflowState.TOPIC_REJECTED:
            lifecycle = "rejected"
        else:
            lifecycle = "doing"
        title, question = _read_project_title_question(project_dir, manifest)
        snapshots[manifest.slug] = ProjectSnapshot(
            slug=manifest.slug,
            title=title,
            question=question,
            state=manifest.state,
            lifecycle=lifecycle,
            progress=progress,
        )
    return snapshots


def compute_novelty_score(
    slug: str,
    title: str,
    question: str,
    projects: Sequence[ProjectSnapshot],
) -> float:
    """Compute deterministic 0..10 novelty score vs existing projects (near-duplicate -> 0)."""
    if not projects:
        return float(CRITERIA_WEIGHTS["novelty_vs_projects"])
    dossier_tokens = normalize_vi_tokens(f"{title} {question}")
    max_sim = 0.0
    for proj in projects:
        if proj.slug == slug:
            return 0.0
        proj_text = f"{proj.title} {proj.question}".strip()
        proj_tokens = normalize_vi_tokens(proj_text)
        if not proj_tokens:
            proj_tokens = normalize_vi_tokens(proj.slug.replace("-", " "))
        sim = jaccard_similarity(dossier_tokens, proj_tokens)
        max_sim = max(max_sim, sim)
    if max_sim >= NOVELTY_DUPLICATE_THRESHOLD:
        return 0.0
    ratio = max(0.0, 1.0 - (max_sim / NOVELTY_DUPLICATE_THRESHOLD))
    return round(CRITERIA_WEIGHTS["novelty_vs_projects"] * ratio, 2)


def compute_weighted_criteria(
    raw_scores: AgentCriterionScores,
    *,
    pmid_doi: str,
    novelty_score: float,
) -> tuple[dict[str, float], float, bool]:
    """Convert 1-5 agent ratings + deterministic signals into weighted 0-100 criteria."""
    valid_ref = has_valid_pmid_doi(pmid_doi)
    evidence_pts = min(
        float(CRITERIA_WEIGHTS["evidence_readiness"]),
        round(
            (raw_scores.evidence_readiness / 5.0) * EVIDENCE_AGENT_MAX
            + (EVIDENCE_PMID_DOI_BONUS if valid_ref else 0.0),
            2,
        ),
    )
    criteria = {
        "audience_demand": round((raw_scores.audience_demand / 5.0) * CRITERIA_WEIGHTS["audience_demand"], 2),
        "harm_prevention": round((raw_scores.harm_prevention / 5.0) * CRITERIA_WEIGHTS["harm_prevention"], 2),
        "story_hook": round((raw_scores.story_hook / 5.0) * CRITERIA_WEIGHTS["story_hook"], 2),
        "evidence_readiness": evidence_pts,
        "tiktok_fit": round((raw_scores.tiktok_fit / 5.0) * CRITERIA_WEIGHTS["tiktok_fit"], 2),
        "novelty_vs_projects": round(max(0.0, min(float(CRITERIA_WEIGHTS["novelty_vs_projects"]), novelty_score)), 2),
        "low_production_cost": round(
            (raw_scores.low_production_cost / 5.0) * CRITERIA_WEIGHTS["low_production_cost"], 2
        ),
    }
    total = round(max(0.0, min(100.0, sum(criteria.values()))), 1)
    return criteria, total, valid_ref


def compute_heuristic_priority(
    dossier: TopicDossier,
    projects: Sequence[ProjectSnapshot],
) -> dict[str, Any]:
    """Deterministic fallback priority score (0-100) when no fresh agent score exists."""
    valid_ref = has_valid_pmid_doi(dossier.pmid_doi)
    novelty = compute_novelty_score(dossier.slug, dossier.title, dossier.question, projects)

    # 1. Audience demand (max 25)
    demand = (dossier.rubric.viral_engagement / 40.0) * 18.0
    if dossier.source_signal.strip():
        demand += 4.0
    if dossier.claim_or_headline.strip():
        demand += 3.0
    demand = round(min(float(CRITERIA_WEIGHTS["audience_demand"]), demand), 2)

    # 2. Harm prevention (max 20)
    harm = (dossier.rubric.urgency_prevention / 25.0) * 16.0
    combined_notes = normalize_vi_text(f"{dossier.doctor_review_points} {dossier.nuance_notes}")
    if any(kw in combined_notes for kw in _HARM_KEYWORDS):
        harm += 4.0
    elif dossier.doctor_review_points.strip():
        harm += 2.0
    harm = round(min(float(CRITERIA_WEIGHTS["harm_prevention"]), harm), 2)

    # 3. Story hook (max 15)
    hook_text = dossier.neutral_hook.strip()
    story = 6.0 if (hook_text and hook_text != dossier.title.strip()) else (4.0 if hook_text else 2.0)
    if dossier.preliminary_verdict.strip():
        story += 5.0
    if dossier.nuance_notes.strip():
        story += 4.0
    story = round(min(float(CRITERIA_WEIGHTS["story_hook"]), story), 2)

    # 4. Evidence readiness (max 15)
    evidence = (dossier.rubric.evidence_readiness / 20.0) * EVIDENCE_AGENT_MAX
    if valid_ref:
        evidence += EVIDENCE_PMID_DOI_BONUS
    evidence = round(min(float(CRITERIA_WEIGHTS["evidence_readiness"]), evidence), 2)

    # 5. TikTok fit (max 10)
    tiktok = (dossier.rubric.short_feasibility / 15.0) * 7.0
    tiktok += 3.0 if dossier.target_seconds <= 180 else 1.0
    tiktok = round(min(float(CRITERIA_WEIGHTS["tiktok_fit"]), tiktok), 2)

    # 7. Low production cost (max 5)
    cost = round(
        min(float(CRITERIA_WEIGHTS["low_production_cost"]), (dossier.rubric.short_feasibility / 15.0) * 5.0),
        2,
    )

    criteria = {
        "audience_demand": demand,
        "harm_prevention": harm,
        "story_hook": story,
        "evidence_readiness": evidence,
        "tiktok_fit": tiktok,
        "novelty_vs_projects": round(novelty, 2),
        "low_production_cost": cost,
    }
    total = round(max(0.0, min(100.0, sum(criteria.values()))), 1)
    if novelty <= 0.0:
        reason = "Điểm dự phòng từ hồ sơ; gần trùng với dự án đã có."
    elif valid_ref:
        reason = "Điểm dự phòng từ hồ sơ (có PMID/DOI sẵn, chưa chấm bằng agent)."
    else:
        reason = "Điểm dự phòng từ hồ sơ (chưa chấm bằng agent)."
    return {
        "source": "heuristic",
        "criteria": criteria,
        "has_valid_pmid_doi": valid_ref,
        "priority_score": total,
        "priority_reason": reason,
        "input_hash": dossier_input_hash(dossier),
    }


def _priority_path(root: Path, slug: str) -> Path:
    return root / INBOX_DIR / f"{slug}.priority.yaml"


def load_priorities(root: Path) -> dict[str, dict[str, Any]]:
    """Load all valid sidecar priority files ``topics/inbox/*.priority.yaml``."""
    inbox_dir = root / INBOX_DIR
    if not inbox_dir.is_dir():
        return {}
    loaded: dict[str, dict[str, Any]] = {}
    for path in sorted(inbox_dir.glob("*.priority.yaml")):
        try:
            record = PriorityRecord.model_validate(read_yaml(path))
        except (OSError, TypeError, ValueError, ValidationError, yaml.YAMLError):
            continue
        loaded[record.slug] = record.model_dump(mode="json")
    return loaded


def is_priority_fresh(dossier: TopicDossier, record: dict[str, Any] | None) -> bool:
    """Return True iff an agent priority record matches the dossier's current input hash."""
    if not isinstance(record, dict):
        return False
    return (
        record.get("source") == "agent"
        and record.get("input_hash") == dossier_input_hash(dossier)
    )


def resolve_dossier_priority(
    dossier: TopicDossier,
    priorities: dict[str, dict[str, Any]],
    projects: Sequence[ProjectSnapshot],
) -> dict[str, Any]:
    """Resolve effective priority for a dossier (fresh agent score or heuristic fallback).

    Recomputes ``novelty_vs_projects`` against current projects so newly created projects
    immediately zero out near-duplicate topics.
    """
    saved = priorities.get(dossier.slug)
    if is_priority_fresh(dossier, saved):
        novelty = compute_novelty_score(dossier.slug, dossier.title, dossier.question, projects)
        criteria = dict(saved.get("criteria") or {})
        criteria["novelty_vs_projects"] = round(novelty, 2)
        total = round(max(0.0, min(100.0, sum(float(v) for v in criteria.values()))), 1)
        return {
            "source": "agent",
            "criteria": criteria,
            "has_valid_pmid_doi": bool(saved.get("has_valid_pmid_doi", False)),
            "priority_score": total,
            "priority_reason": str(saved.get("priority_reason") or ""),
            "model": str(saved.get("model") or ""),
            "scored_at": saved.get("scored_at"),
            "input_hash": saved.get("input_hash"),
        }
    return compute_heuristic_priority(dossier, projects)


def assign_priority_tiers(todo_items: list[dict[str, Any]]) -> None:
    """Assign relative priority tiers (15% high, 35% medium, 50% low) in-place on sorted todo items."""
    n = len(todo_items)
    if n == 0:
        return
    high_end = max(1, math.ceil(n * 0.15))
    medium_end = max(high_end, min(n, math.ceil(n * 0.50)))
    for idx, item in enumerate(todo_items):
        if idx < high_end:
            tier = "high"
        elif idx < medium_end:
            tier = "medium"
        else:
            tier = "low"
        item["priority_tier"] = tier
        item["priority_tier_label"] = PRIORITY_TIER_LABELS[tier]


def build_scoring_prompt(
    batch: Sequence[TopicDossier],
    report_path: Path,
    *,
    skills_block: str,
    hard_rules: Sequence[str],
) -> str:
    """Build the Vietnamese comparative scoring prompt for a batch of up to 10 dossiers."""
    max_fives = max(1, math.floor(len(batch) * 0.2)) if len(batch) >= 5 else 1
    payload = {"items": [dossier_scoring_payload(d) for d in batch]}
    return (
        "# Nhiệm vụ Researcher: Chấm điểm ưu tiên đề tài (`topic_priority`)\n\n"
        f"Bạn đang chấm tương đối một lô gồm **{len(batch)} đề tài** sức khỏe dự phòng.\n"
        f"Ghi kết quả duy nhất vào `{report_path}` dạng YAML (hoặc JSON) có khóa `items: [...]`.\n\n"
        "## Định dạng bắt buộc cho mỗi phần tử trong `items`\n"
        "- `slug`: giữ nguyên chính xác slug từ đầu vào (đủ mọi đề tài trong lô, không thêm/bớt/trùng).\n"
        "- `scores`: đối tượng gồm đúng 6 khóa số nguyên từ `1` đến `5`:\n"
        "  - `audience_demand` (Nhu cầu người xem, trọng số 25):\n"
        "    1 = rất ít người hỏi/không có tín hiệu rõ; 2 = ngách hẹp; 3 = phổ biến vừa phải;\n"
        "    4 = nhiều người gặp và có tín hiệu báo/MXH rõ; 5 = cực kỳ phổ biến, đang nóng hoặc lặp lại nhiều.\n"
        "  - `harm_prevention` (Hại nếu hiểu sai & giá trị phòng bệnh, trọng số 20):\n"
        "    1 = hiểu sai ít gây hại; 2 = bất tiện nhẹ; 3 = ảnh hưởng sức khỏe đáng kể;\n"
        "    4 = hiểu sai dễ bỏ trị/dùng sai gây biến chứng rõ; 5 = nguy cơ hại nghiêm trọng hoặc phòng bệnh thiết yếu.\n"
        "  - `story_hook` (Điều thú vị/bất ngờ, dễ kể chuyện, trọng số 15):\n"
        "    1 = khô khan, ai cũng biết; 2 = ít điểm mới; 3 = có góc nhìn rõ ràng;\n"
        "    4 = có hiểu lầm ngược đời/chi tiết gây tò mò; 5 = cú twist khoa học rất đắt, mở đầu hút ngay.\n"
        "  - `evidence_readiness` (Độ sẵn bằng chứng: guideline, tổng quan, RCT, trọng số 15):\n"
        "    1 = chủ yếu ý kiến/truyền miệng; 2 = nghiên cứu nhỏ lẻ; 3 = có nghiên cứu quan sát/khuyến cáo sơ bộ;\n"
        "    4 = có tổng quan/RCT rõ; 5 = đồng thuận guideline lớn hoặc nhiều tổng quan hệ thống/RCT vững.\n"
        "  - `tiktok_fit` (Kể trọn vẹn trên TikTok: 1 video <= 3 phút hoặc chia P1, P2 mạch lạc, trọng số 10):\n"
        "    1 = quá dàn trải, khó gói gọn; 2 = nhiều điều kiện rắc rối; 3 = kể được nếu cắt gọn;\n"
        "    4 = mạch gọn 1–3 phút rõ ràng; 5 = cấu trúc cực gọn, kết đọng ngay trên video ngắn.\n"
        "  - `low_production_cost` (Chi phí dựng thấp, trọng số 5):\n"
        "    1 = cần rất nhiều hình giải phẫu phức tạp/cảnh quay riêng; 2 = cần nhiều minh họa tùy biến;\n"
        "    3 = mức trung bình; 4 = chủ yếu sơ đồ/chữ/minh họa đơn giản; 5 = rất dễ dựng, ít cảnh phức tạp.\n"
        "- `reason`: đúng **1 câu tiếng Việt** ngắn gọn giải thích vì sao nên hoặc chưa nên làm đề tài này ngay bây giờ.\n\n"
        "## Luật phân bổ tương đối trong lô (BẮT BUỘC)\n"
        "- Dùng hết thang điểm 1–5 để phân hóa rõ đề tài mạnh và yếu trong lô, KHÔNG chấm đồng loạt 4–5.\n"
        f"- Với **mỗi tiêu chí**, tối đa **{max_fives}/{len(batch)}** đề tài được nhận điểm `5` (tối đa 2/10).\n"
        "- **KHÔNG bịa nguồn**: tuyệt đối không thêm PMID/DOI mới và không suy diễn dữ liệu ngoài hồ sơ đầu vào; "
        "chỉ chấm dựa trên thông tin có trong JSON bên dưới.\n\n"
        f"Dữ liệu đầu vào JSON:\n{json.dumps(payload, ensure_ascii=False)}\n\n"
        f"{skills_block}\n"
        "## Quy tắc cứng\n" + "\n".join(f"- {rule}" for rule in hard_rules) + "\n"
    )


def _load_all_dossiers(root: Path) -> list[TopicDossier]:
    inbox_dir = root / INBOX_DIR
    if not inbox_dir.is_dir():
        return []
    dossiers: list[TopicDossier] = []
    for path in sorted(inbox_dir.glob("*.dossier.yaml")):
        try:
            dossiers.append(TopicDossier.model_validate(read_yaml(path)))
        except (OSError, TypeError, ValueError, ValidationError, yaml.YAMLError):
            continue
    return dossiers


def _select_target_dossiers(
    root: Path,
    *,
    slugs: Sequence[str] | None,
    only_stale: bool,
    priorities: dict[str, dict[str, Any]],
    projects: dict[str, ProjectSnapshot],
) -> tuple[list[TopicDossier], int]:
    all_dossiers = _load_all_dossiers(root)
    by_slug = {d.slug: d for d in all_dossiers}
    queued_slugs = {entry.slug for entry in load_queue(root)}

    if slugs is not None:
        selected: list[TopicDossier] = []
        for raw_slug in slugs:
            slug = str(raw_slug).strip()
            if slug not in by_slug:
                raise LookupError(f"Không tìm thấy hồ sơ đề tài {slug!r} trong topics/inbox.")
            selected.append(by_slug[slug])
    else:
        selected = [
            d
            for d in all_dossiers
            if d.status != "rejected" and d.slug not in queued_slugs and d.slug not in projects
        ]

    if not only_stale:
        return selected, 0

    to_score: list[TopicDossier] = []
    skipped = 0
    for dossier in selected:
        if is_priority_fresh(dossier, priorities.get(dossier.slug)):
            skipped += 1
        else:
            to_score.append(dossier)
    return to_score, skipped


def rescore_inbox(
    root: Path,
    *,
    slugs: Sequence[str] | None = None,
    only_stale: bool = True,
    invoke=invoke_with_failover,
    now: Callable[[], datetime] = lambda: datetime.now().astimezone(),
) -> dict[str, Any]:
    """Score undecided (or requested) inbox dossiers in batches of 10 via the researcher agent."""
    from healthvideo.workflows.runner import HARD_RULES

    current_now = now()
    projects_map = scan_projects(root)
    projects_list = list(projects_map.values())
    priorities = load_priorities(root)
    targets, skipped = _select_target_dossiers(
        root,
        slugs=slugs,
        only_stale=only_stale,
        priorities=priorities,
        projects=projects_map,
    )

    if not targets:
        return {
            "scored": 0,
            "errors": 0,
            "skipped": skipped,
            "batches": 0,
            "scored_slugs": [],
            "failed_batches": [],
        }

    log_dir = root / "topics/logs/researcher"
    log_dir.mkdir(parents=True, exist_ok=True)
    company = load_company()
    skills_block = role_skill_block("researcher", company)
    slots = company.chain("researcher")

    scored_slugs: list[str] = []
    error_count = 0
    failed_batches: list[dict[str, Any]] = []
    batches = [targets[i : i + BATCH_SIZE] for i in range(0, len(targets), BATCH_SIZE)]

    for batch_idx, batch in enumerate(batches, start=1):
        report_path = log_dir / f"priority-{current_now:%Y%m%dT%H%M%S}-b{batch_idx:03d}.yaml"
        report_path.unlink(missing_ok=True)
        prompt = build_scoring_prompt(
            batch,
            report_path,
            skills_block=skills_block,
            hard_rules=HARD_RULES,
        )
        result = invoke(
            slots,
            prompt,
            cwd=root,
            log_dir=log_dir,
            role="researcher",
            slug="chung",
            step="topic_research",
        )
        batch_slugs = [d.slug for d in batch]
        if not result.ok or not report_path.is_file():
            error_count += len(batch)
            failed_batches.append(
                {
                    "batch": batch_idx,
                    "slugs": batch_slugs,
                    "error": "Agent không hoàn thành hoặc không ghi tệp kết quả.",
                }
            )
            continue

        try:
            raw = read_agent_yaml(report_path)
            parsed = AgentBatchResponse.model_validate(raw)
        except (OSError, TypeError, ValueError, ValidationError, yaml.YAMLError) as exc:
            error_count += len(batch)
            failed_batches.append(
                {
                    "batch": batch_idx,
                    "slugs": batch_slugs,
                    "error": f"Đầu ra lô không hợp lệ: {exc}",
                }
            )
            continue

        returned_slugs = [item.slug for item in parsed.items]
        if len(set(returned_slugs)) != len(returned_slugs) or set(returned_slugs) != set(batch_slugs):
            error_count += len(batch)
            failed_batches.append(
                {
                    "batch": batch_idx,
                    "slugs": batch_slugs,
                    "error": "Danh sách slug trả về không khớp chính xác với lô đầu vào.",
                }
            )
            continue

        by_slug = {d.slug: d for d in batch}
        model_label = f"{result.agent}:{result.model}" if getattr(result, "model", "") else str(result.agent)
        for rating in parsed.items:
            dossier = by_slug[rating.slug]
            novelty = compute_novelty_score(dossier.slug, dossier.title, dossier.question, projects_list)
            criteria, total, valid_ref = compute_weighted_criteria(
                rating.scores,
                pmid_doi=dossier.pmid_doi,
                novelty_score=novelty,
            )
            record = PriorityRecord(
                slug=dossier.slug,
                source="agent",
                raw_scores=rating.scores.model_dump(),
                criteria=criteria,
                has_valid_pmid_doi=valid_ref,
                priority_score=total,
                priority_reason=rating.reason.strip(),
                scored_at=current_now,
                model=model_label,
                input_hash=dossier_input_hash(dossier),
            )
            write_yaml_atomic(_priority_path(root, dossier.slug), record.model_dump(mode="json"))
            scored_slugs.append(dossier.slug)

    return {
        "scored": len(scored_slugs),
        "errors": error_count,
        "skipped": skipped,
        "batches": len(batches),
        "scored_slugs": scored_slugs,
        "failed_batches": failed_batches,
    }
