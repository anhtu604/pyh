"""Deterministic case-conference contract, validator, loader, and prompt renderer.

When a critic/maker issue repeats across rounds, exceeds role edit scope, or needs
a new visual asset, a single-round case conference gathers one Position from the
requester and each invited owner, then the senior coordinator records one Decision
(`assign`, `ask_doctor`, or `drop_issue`) without bypassing medical/video gates.
"""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from healthvideo.storage.files import (
    AgentEncodingError,
    canonical_json_hash,
    read_agent_yaml,
)
from healthvideo.workflows import doctor_questions, incidents

PROMPTS_DIR = Path(__file__).resolve().parents[1] / "prompts"
STATION = "case_conference"

TriggerKind = Literal["repeat_issue", "out_of_scope", "needs_new_visual"]
DecisionKind = Literal["assign", "ask_doctor", "drop_issue"]
PromptKind = Literal["critic", "owner", "chair"]

_STATION_BY_REQUESTER: dict[str, str] = {
    "script_critic": "07",
    "art_director": "08",
    "product_critic": "12",
}

_FILE_EXT_FIELD_RE = re.compile(
    r"^(.+\.(?:yaml|yml|json|md|tsx|ts|py|png|jpg|jpeg|svg|wav|mp4))/(.+)$"
)
_DROP_CONSENT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bchưa\s+(?:thể\s+)?kiểm(?:\s+chứng)?\s+được\b"),
    re.compile(r"\bkhông\s+(?:thể\s+)?kiểm(?:\s+chứng)?\s+được\b"),
    re.compile(r"\bkhông\s+cần(?:\s+thiết|\s+sửa|\s+nữa)?\b"),
    re.compile(r"\bđồng\s+ý\s+bỏ\b"),
    re.compile(r"\brút\s+(?:lại\s+)?issue\b"),
    re.compile(r"\bbỏ\s+issue\b"),
    re.compile(r"\bunverified\b"),
    re.compile(r"\bdrop_issue\b"),
)
_DROP_REFUSAL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bkhông\s+đồng\s+ý\s+bỏ\b"),
    re.compile(r"\bkhông\s+thể\s+bỏ\b"),
    re.compile(r"\bkhông\s+bỏ\s+issue\b"),
)


def conference_id_for(slug: str, revision: str, issue_id: str) -> str:
    """Return a deterministic 16-hex identifier for (slug, revision, issue_id)."""
    clean_slug = str(slug).strip()
    clean_rev = str(revision).strip()
    clean_issue = str(issue_id).strip()
    if not clean_slug or not clean_rev or not clean_issue:
        raise ValueError("slug, revision và issue_id không được rỗng khi tạo conference_id.")
    return canonical_json_hash({
        "slug": clean_slug,
        "revision": clean_rev,
        "issue_id": clean_issue,
    })[:16]


class ConferenceIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    issue_id: str = Field(min_length=1)
    at: str = Field(min_length=1)
    criterion: str = Field(min_length=1)
    problem: str = Field(min_length=1)
    requested_fix: str = Field(min_length=1)


class RoleCapability(BaseModel):
    model_config = ConfigDict(extra="forbid")

    can_edit: list[str] = Field(default_factory=list)
    can_generate: bool = False


class ConferenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str = Field(min_length=1)
    revision: str = Field(min_length=1)
    conference_id: str = ""
    trigger: TriggerKind
    issue: ConferenceIssue
    related_issues: list[ConferenceIssue] = Field(default_factory=list)
    requester_role: str = Field(min_length=1)
    roles: dict[str, RoleCapability]
    locked: list[str] = Field(default_factory=list)
    history: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _ensure_conference_id(self) -> ConferenceRequest:
        clean = self.conference_id.strip()
        self.conference_id = (
            clean
            if clean
            else conference_id_for(self.slug, self.revision, self.issue.issue_id)
        )
        return self


class Position(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: str = Field(min_length=1)
    can_do: list[str] = Field(default_factory=list)
    cannot_do: list[str] = Field(default_factory=list)
    proposal: str = Field(min_length=1)
    needs: list[str] = Field(default_factory=list)
    absent: bool = False
    absence_reason: str | None = None

    @model_validator(mode="after")
    def _check_absence(self) -> Position:
        if self.absent:
            if not (self.absence_reason or "").strip() or self.can_do or self.cannot_do or self.needs:
                raise ValueError("Vai vắng cần lý do và không được có ý kiến chuyên môn.")
        elif self.absence_reason is not None:
            raise ValueError("Chỉ vai vắng mới có absence_reason.")
        return self


class DecisionOption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1)
    effect: str = Field(min_length=1)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: DecisionKind
    owner_role: str | None = None
    action: str | None = None
    targets: list[str] = Field(default_factory=list)
    close_criteria: list[str] = Field(default_factory=list)
    question: str | None = None
    options: list[DecisionOption] = Field(default_factory=list)
    recommended: DecisionOption | str | None = None
    reason: str | None = None

    @model_validator(mode="after")
    def _default_recommended(self) -> Decision:
        if self.kind == "ask_doctor" and self.recommended is None and self.options:
            self.recommended = self.options[0]
        return self


class ConferenceRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conference_id: str = Field(min_length=1)
    positions: list[Position] = Field(default_factory=list)
    decision: Decision


def _extract_open_issues_in_round(round_data: Mapping[str, Any]) -> dict[str, dict[str, str]]:
    """Extract open issues in one round as ``{issue_id: {slug, revision, conference_id}}``."""
    round_slug = str(round_data.get("slug") or "").strip()
    round_rev = str(round_data.get("revision") or "").strip()
    round_cid = str(round_data.get("conference_id") or "").strip()

    if "issues" in round_data or "issue_statuses" in round_data:
        raw_issues = round_data.get("issues")
        by_id: dict[str, Mapping[str, Any]] = {}
        if isinstance(raw_issues, Sequence) and not isinstance(raw_issues, (str, bytes)):
            for item in raw_issues:
                if isinstance(item, Mapping):
                    iid = str(item.get("issue_id") or "").strip()
                    if iid:
                        by_id[iid] = item

        statuses = round_data.get("issue_statuses")
        open_ids: set[str] = set()
        if isinstance(statuses, Mapping) and statuses:
            for raw_id, status in statuses.items():
                iid = str(raw_id or "").strip()
                if not iid:
                    continue
                if (
                    status in {"still_open", "open", True}
                    and by_id.get(iid, {}).get("kind") != "unverified"
                ):
                    open_ids.add(iid)
        else:
            for iid, item in by_id.items():
                if item.get("kind") == "unverified":
                    continue
                if item.get("open") is False:
                    continue
                status = item.get("status", "still_open")
                if status in {"still_open", "open", True}:
                    open_ids.add(iid)

        result: dict[str, dict[str, str]] = {}
        for iid in open_ids:
            item = by_id.get(iid, {})
            item_cid = str(item.get("conference_id") or "").strip()
            if not item_cid and len(open_ids) == 1 and round_cid:
                item_cid = round_cid
            result[iid] = {
                "slug": str(item.get("slug") or round_slug).strip(),
                "revision": str(item.get("revision") or round_rev).strip(),
                "conference_id": item_cid,
            }
        return result

    iid = str(round_data.get("issue_id") or "").strip()
    if not iid or round_data.get("kind") == "unverified":
        return {}
    if "open" in round_data:
        is_open = bool(round_data["open"])
    elif "status" in round_data:
        is_open = round_data["status"] in {"still_open", "open", True}
    else:
        is_open = True
    if not is_open:
        return {}
    return {
        iid: {
            "slug": round_slug,
            "revision": round_rev,
            "conference_id": round_cid,
        }
    }


def _resolve_round_conference_id(
    issue_id: str,
    per_round_open: Sequence[dict[str, dict[str, str]]],
) -> str:
    """Resolve stable conference_id for ``issue_id`` from round metadata."""
    slug = ""
    revision = ""
    for round_map in reversed(per_round_open):
        meta = round_map.get(issue_id)
        if not meta:
            continue
        if meta["conference_id"]:
            return meta["conference_id"]
        slug = slug or meta["slug"]
        revision = revision or meta["revision"]
    if slug and revision:
        return conference_id_for(slug, revision, issue_id)
    return issue_id


def should_convene(
    issue_rounds: list[dict[str, Any]],
    *,
    out_of_scope: bool,
    already_held: set[str],
) -> bool:
    """Return True when an open issue repeated >=2 consecutive rounds or is out of scope,
    and its conference_id has not been held yet.
    """
    if not issue_rounds:
        return False
    parsed_rounds = [
        _extract_open_issues_in_round(row) if isinstance(row, Mapping) else {}
        for row in issue_rounds
    ]
    latest_open = parsed_rounds[-1]
    if not latest_open:
        return False

    prev_open = parsed_rounds[-2] if len(parsed_rounds) >= 2 else {}
    for issue_id in latest_open:
        repeated = issue_id in prev_open
        if not (repeated or out_of_scope):
            continue
        cid = _resolve_round_conference_id(issue_id, parsed_rounds)
        if cid not in already_held and issue_id not in already_held:
            return True
    return False


def _normalize_target_string(raw: str) -> str:
    cleaned = raw.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def _is_unsafe_path(file_part: str) -> bool:
    if not file_part or file_part.startswith("/") or ":" in file_part:
        return True
    return ".." in PurePosixPath(file_part).parts


def _split_target_locator(raw: str) -> tuple[str, str | None]:
    """Split ``file[:field]``, ``file#field``, or ``file.ext/field`` into (file, field)."""
    cleaned = _normalize_target_string(raw)
    for sep in (":", "#"):
        if sep in cleaned:
            file_part, field_part = cleaned.split(sep, 1)
            return file_part.strip(), (field_part.strip() or None)
    ext_match = _FILE_EXT_FIELD_RE.match(cleaned)
    if ext_match:
        return ext_match.group(1).strip(), (ext_match.group(2).strip() or None)
    return cleaned, None


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    norm = _normalize_target_string(pattern)
    parts: list[str] = ["^"]
    idx = 0
    length = len(norm)
    while idx < length:
        if norm.startswith("/**/", idx):
            parts.append("(?:/.+/|/)")
            idx += 4
        elif norm.startswith("**/", idx):
            parts.append("(?:.+/|)")
            idx += 3
        elif norm.startswith("/**", idx) and idx + 3 == length:
            parts.append("(?:/.*)?")
            idx += 3
        elif norm.startswith("**", idx):
            parts.append(".*")
            idx += 2
        elif norm[idx] == "*":
            parts.append("[^/]*")
            idx += 1
        elif norm[idx] == "?":
            parts.append("[^/]")
            idx += 1
        else:
            parts.append(re.escape(norm[idx]))
            idx += 1
    parts.append("$")
    return re.compile("".join(parts))


def _glob_match(path: str, pattern: str) -> bool:
    clean_path = _normalize_target_string(path)
    clean_pattern = _normalize_target_string(pattern)
    if not clean_path or not clean_pattern:
        return False
    return bool(_glob_to_regex(clean_pattern).match(clean_path))


def _field_matches(target_field: str, pattern_field: str) -> bool:
    tf = target_field.strip()
    pf = pattern_field.strip()
    if not tf or not pf:
        return False
    if fnmatch.fnmatchcase(tf, pf):
        return True
    if "*" not in pf and "?" not in pf and "[" not in pf:
        tokens = [seg for seg in re.split(r"[./\[\]]+", tf) if seg]
        if pf in tokens:
            return True
    return False


def _target_matches_can_edit(target: str, allowed_patterns: Sequence[str]) -> bool:
    t_file, t_field = _split_target_locator(target)
    if _is_unsafe_path(t_file):
        return False
    for raw_pat in allowed_patterns:
        p_file, p_field = _split_target_locator(raw_pat)
        if not _glob_match(t_file, p_file):
            continue
        if p_field is None:
            return True
        if t_field is not None and _field_matches(t_field, p_field):
            return True
    return False


def _target_is_locked(target: str, locked_entries: Sequence[str]) -> bool:
    t_file, t_field = _split_target_locator(target)
    for raw_lock in locked_entries:
        l_file, l_field = _split_target_locator(raw_lock)
        if not l_file:
            continue
        # Bare field name lock (e.g. "narration")
        if l_field is None and "/" not in l_file and "." not in l_file and "*" not in l_file:
            if t_file == l_file or (t_field is not None and _field_matches(t_field, l_file)):
                return True
            continue
        if l_field is None:
            if _glob_match(t_file, l_file):
                return True
            if "*" not in l_file and "?" not in l_file and l_file.startswith(f"{t_file.rstrip('/')}/"):
                return True
        else:
            if _glob_match(t_file, l_file) and t_field is not None and _field_matches(t_field, l_field):
                return True
    return False


def _critic_agrees_to_drop(position: Position) -> bool:
    if position.absent:
        return False
    statements = [position.proposal, *position.can_do, *position.cannot_do]
    combined = " ; ".join(s.casefold() for s in statements if s and s.strip())
    if not combined:
        return False
    if any(refusal.search(combined) for refusal in _DROP_REFUSAL_PATTERNS):
        return False
    return any(pattern.search(combined) for pattern in _DROP_CONSENT_PATTERNS)


def validate_record(request: ConferenceRequest, record: ConferenceRecord) -> list[str]:
    """Validate a ConferenceRecord against a ConferenceRequest; empty list means valid."""
    errors: list[str] = []

    if record.conference_id != request.conference_id:
        errors.append(
            f"conference_id không khớp: biên bản={record.conference_id!r}, "
            f"yêu cầu={request.conference_id!r}."
        )

    seen_roles: set[str] = set()
    duplicate_roles: list[str] = []
    for pos in record.positions:
        if pos.role in seen_roles and pos.role not in duplicate_roles:
            duplicate_roles.append(pos.role)
        seen_roles.add(pos.role)
    if duplicate_roles:
        errors.append(
            f"Vi phạm giới hạn một vòng hội chẩn: vai bị lặp position {duplicate_roles}."
        )

    invited_owners = [role for role in request.roles if role != request.requester_role]
    expected_roles = {request.requester_role, *invited_owners}
    if request.requester_role not in seen_roles:
        errors.append(f"Thiếu position của người chấm ({request.requester_role}).")
    missing_owners = [role for role in invited_owners if role not in seen_roles]
    if missing_owners:
        errors.append(f"Thiếu position của vai sở hữu được mời: {missing_owners}.")
    unexpected_roles = sorted(seen_roles - expected_roles)
    if unexpected_roles:
        errors.append(f"Có position của vai không được mời: {unexpected_roles}.")

    decision = record.decision
    if decision.kind == "assign":
        owner = (decision.owner_role or "").strip()
        if not owner:
            errors.append("Quyết định assign thiếu owner_role.")
        elif owner == request.requester_role or owner not in request.roles:
            errors.append(f"owner_role {owner!r} không thuộc danh sách vai sở hữu hợp lệ.")
        elif any(pos.role == owner and pos.absent for pos in record.positions):
            errors.append(f"Không được giao sửa cho vai vắng mặt {owner!r}.")
        else:
            capability = request.roles[owner]
            if request.trigger == "needs_new_visual" and not capability.can_generate:
                errors.append(
                    f"Issue cần hình mới (needs_new_visual) không được giao cho vai "
                    f"{owner!r} vì can_generate=False."
                )
            for target in decision.targets:
                if not _target_matches_can_edit(target, capability.can_edit):
                    errors.append(
                        f"Đích {target!r} nằm ngoài quyền can_edit của vai {owner!r}."
                    )

        if not (decision.action or "").strip():
            errors.append("Quyết định assign thiếu mô tả action.")

        clean_targets = [t.strip() for t in decision.targets if t and t.strip()]
        if not clean_targets or len(clean_targets) != len(decision.targets):
            errors.append("Quyết định assign cần ít nhất một đích hợp lệ trong targets.")
        for target in clean_targets:
            if _target_is_locked(target, request.locked):
                errors.append(
                    f"Đích {target!r} thuộc vùng đã khóa bởi cổng duyệt y khoa (locked)."
                )

        clean_criteria = [c.strip() for c in decision.close_criteria if c and c.strip()]
        if not clean_criteria or len(clean_criteria) != len(decision.close_criteria):
            errors.append("close_criteria không được rỗng khi giao sửa (assign).")

    elif decision.kind == "ask_doctor":
        if not (decision.question or "").strip():
            errors.append("Quyết định ask_doctor thiếu nội dung câu hỏi (question).")
        if not 2 <= len(decision.options) <= 3:
            errors.append(
                f"ask_doctor phải có từ 2 đến 3 phương án (nhận {len(decision.options)})."
            )
        else:
            labels = [opt.label.strip() for opt in decision.options]
            effects = [opt.effect.strip() for opt in decision.options]
            if any(not lb for lb in labels) or any(not ef for ef in effects):
                errors.append("Mỗi phương án ask_doctor phải có label và effect không rỗng.")
            if len(set(labels)) != len(labels):
                errors.append("Các phương án ask_doctor không được trùng label.")
            if all(option_action(opt.label) == "pause" for opt in decision.options):
                errors.append("ask_doctor không được chỉ có phương án Tạm dừng.")
            first = decision.options[0]
            rec = decision.recommended
            rec_matches = (
                (isinstance(rec, DecisionOption) and rec == first)
                or (isinstance(rec, str) and rec.strip() == first.label.strip())
            )
            if not rec_matches:
                errors.append(
                    "Phương án đề xuất (recommended) phải đứng đầu danh sách options[0]."
                )

    elif decision.kind == "drop_issue":
        if not (decision.reason or "").strip():
            errors.append("Quyết định drop_issue thiếu lý do (reason).")
        requester_positions = [
            pos for pos in record.positions if pos.role == request.requester_role
        ]
        if not requester_positions or not _critic_agrees_to_drop(requester_positions[0]):
            errors.append(
                "drop_issue chỉ hợp lệ khi người chấm đồng ý trong position rằng "
                "điều đó chưa kiểm được hoặc không cần."
            )

    return errors


def load_record(path: Path | str, request: ConferenceRequest) -> ConferenceRecord:
    """Load and validate a YAML ConferenceRecord, raising IncidentError on failure."""
    file_path = Path(path)
    target = incidents.Target(file=file_path.as_posix())

    if not file_path.exists():
        raise incidents.IncidentError(
            incidents.Incident(
                revision=request.revision,
                station=STATION,
                code="conference.missing",
                target=target,
                input_hash=request.conference_id,
                klass="transient",
                message=f"Thiếu biên bản hội chẩn tại {file_path.as_posix()}.",
            )
        )

    try:
        if not file_path.is_file():
            raise ValueError(f"Đường dẫn biên bản không phải tệp hợp lệ: {file_path.as_posix()}")
        raw = read_agent_yaml(file_path)
        record = ConferenceRecord.model_validate(raw)
    except (
        OSError,
        UnicodeError,
        AgentEncodingError,
        TypeError,
        ValueError,
        yaml.YAMLError,
        ValidationError,
    ) as exc:
        raise incidents.IncidentError(
            incidents.Incident(
                revision=request.revision,
                station=STATION,
                code="conference.invalid",
                target=target,
                input_hash=request.conference_id,
                klass="deterministic_data",
                message=f"Biên bản hội chẩn không hợp lệ: {exc}",
            )
        ) from exc

    errors = validate_record(request, record)
    if errors:
        raise incidents.IncidentError(
            incidents.Incident(
                revision=request.revision,
                station=STATION,
                code="conference.invalid",
                target=target,
                input_hash=request.conference_id,
                klass="deterministic_data",
                message="; ".join(errors),
                details={"errors": errors},
            )
        )

    return record


def option_action(label: str) -> str:
    label = " ".join(label.casefold().split())
    if label in {"bỏ issue", "bỏ issue này", "đóng issue"}:
        return "drop_issue"
    if label in {"tạm dừng", "tạm dừng dự án"}:
        return "pause"
    if label.startswith(("mở phạm vi ", "mở lại trình bày ")):
        return "request_scope"
    return ""


def to_doctor_question(
    request: ConferenceRequest,
    record: ConferenceRecord,
    *,
    blocking_safety: bool | None = None,
) -> dict[str, Any]:
    """Build keyword arguments matching ``doctor_questions.ask(root, **payload)``."""
    if record.decision.kind != "ask_doctor":
        raise ValueError("Chỉ dựng câu hỏi bác sĩ khi decision.kind == 'ask_doctor'.")
    errors = validate_record(request, record)
    if errors:
        raise ValueError("; ".join(errors))

    station = _STATION_BY_REQUESTER.get(request.requester_role, STATION)
    context = [
        {
            "code": issue.issue_id.strip()[:40],
            "location": issue.at.strip()[:80],
            "summary": " ".join(f"[{issue.criterion}] {issue.problem}".split()),
        }
        for issue in (request.issue, *request.related_issues)
    ]
    for item in context:
        if len(item["summary"]) > doctor_questions.MAX_SUMMARY_CHARS:
            item["summary"] = item["summary"][: doctor_questions.MAX_SUMMARY_CHARS - 1].rstrip() + "…"
    options = []
    for idx, opt in enumerate(record.decision.options, start=1):
        label = " ".join(opt.label.split())
        action = option_action(label)
        if action == "drop_issue" and blocking_safety:
            continue
        if len(label) > 72:
            label = label[:71].rsplit(" ", 1)[0] + "…"
        options.append({"id": f"opt_{idx}", "label": label, "detail": opt.effect.strip(),
                        **({"action": action} if action else {})})
    if blocking_safety is False and all(opt.get("action") != "drop_issue" for opt in options):
        options.append({"id": "drop", "label": "Bỏ issue này", "action": "drop_issue",
                        "detail": "Đóng các điểm trong câu hỏi và tiếp tục kiểm tra bản hiện tại."})

    return {
        "slug": request.slug,
        "station": station,
        "kind": "case_conference",
        "question": (record.decision.question or "").strip(),
        "context": context,
        "options": options,
        "allow_free_text": True,
        "fingerprint": request.conference_id,
        "signature": f"case_conference:{request.conference_id}",
    }


def _default_output_path(
    kind: PromptKind,
    request: ConferenceRequest,
    role: str | None = None,
) -> str:
    base = (
        Path("projects")
        / request.slug
        / "revisions"
        / request.revision
        / "reviews"
        / "conferences"
        / request.conference_id
    )
    if kind == "critic":
        return (base / f"position-{request.requester_role}.yaml").as_posix()
    if kind == "owner":
        invited = [r for r in request.roles if r != request.requester_role]
        default_owner = role or (invited[0] if len(invited) == 1 else "<role>")
        return (base / f"position-{default_owner}.yaml").as_posix()
    return (base / "record.yaml").as_posix()


def render_prompt(
    kind: PromptKind,
    request: ConferenceRequest,
    positions: Sequence[Position | Mapping[str, Any]] = (),
    *,
    output_path: Path | str | None = None,
    role: str | None = None,
) -> str:
    """Render the Vietnamese case-conference prompt for ``critic``, ``owner``, or ``chair``."""
    if kind not in {"critic", "owner", "chair"}:
        raise ValueError(f"Loại prompt hội chẩn không hợp lệ: {kind!r}")

    template_path = PROMPTS_DIR / f"case_conference_{kind}.md"
    template = template_path.read_text(encoding="utf-8")

    normalized_positions = [
        (pos if isinstance(pos, Position) else Position.model_validate(pos)).model_dump(
            mode="json", exclude_unset=True,
        )
        for pos in positions
    ]
    request_yaml = yaml.safe_dump(
        request.model_dump(mode="json"),
        allow_unicode=True,
        sort_keys=False,
    ).strip()
    positions_yaml = (
        yaml.safe_dump(normalized_positions, allow_unicode=True, sort_keys=False).strip()
        if normalized_positions
        else "[]"
    )

    invited = [r for r in request.roles if r != request.requester_role]
    owner_label = role or (", ".join(invited) if invited else "<owner_role>")
    resolved_output = (
        Path(output_path).as_posix()
        if output_path is not None
        else _default_output_path(kind, request, role=role)
    )

    substitutions = {
        "conference_id": request.conference_id,
        "requester_role": request.requester_role,
        "owner_role": owner_label,
        "output_path": resolved_output,
        "request_yaml": request_yaml,
        "positions_yaml": positions_yaml,
    }
    return re.sub(
        r"\{(conference_id|requester_role|owner_role|output_path|request_yaml|positions_yaml)\}",
        lambda match: substitutions[match.group(1)],
        template,
    )
