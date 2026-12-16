"""Transactional creation of revisioned schema-2.0 projects."""

from __future__ import annotations

import re
import shutil
from datetime import datetime
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

from healthvideo.domain.project_v2 import (
    RESUMABLE_SIDE_STATES,
    ProjectManifestV2,
    WorkflowState,
)
from healthvideo.domain.queue import (
    DEFAULT_DISTRIBUTION,
    SERIES_DISTRIBUTION,
    TIKTOK_FULL_DISTRIBUTION,
    Distribution,
)
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.storage.queue import load_queue

DISTRIBUTION_ARTIFACT = "distribution.yaml"
DISTRIBUTION_HISTORY_ARTIFACT = "distribution-history.yaml"
_VALID_DISTRIBUTIONS: frozenset[str] = frozenset({
    DEFAULT_DISTRIBUTION,
    SERIES_DISTRIBUTION,
    TIKTOK_FULL_DISTRIBUTION,
})
_SLUG_RE = re.compile(r"^[a-z0-9-]+$")
_PRE_MEDICAL_GATE_STATES: frozenset[WorkflowState] = frozenset({
    WorkflowState.IDEA,
    WorkflowState.TOPIC_SELECTED,
    WorkflowState.RESEARCH_IN_PROGRESS,
    WorkflowState.EVIDENCE_READY,
    WorkflowState.DRAFT_READY,
})
_POST_MEDICAL_SWITCHABLE_STATES: frozenset[WorkflowState] = frozenset({
    WorkflowState.MEDICALLY_APPROVED,
    WorkflowState.PRODUCTION_IN_PROGRESS,
    WorkflowState.AWAITING_VIDEO_REVIEW,
    WorkflowState.NEEDS_PRODUCTION_REVISION,
})
_POST_VIDEO_LOCKED_STATES: frozenset[WorkflowState] = frozenset({
    WorkflowState.VIDEO_APPROVED,
    WorkflowState.PACKAGED,
    WorkflowState.PUBLISHED_MANUAL,
})

REVISION_DIRECTORIES = (
    "topic",
    "evidence",
    "script",
    "storyboard",
    "handoffs",
    "reviews",
    "audio",
    "assets",
    "renders",
    "publish",
)


def project_distribution(project_dir: Path) -> Distribution:
    """Đọc lựa chọn lúc khởi tạo, với dự án cũ ngầm dùng dạng trích đoạn."""
    path = project_dir / DISTRIBUTION_ARTIFACT
    if not path.is_file():
        return DEFAULT_DISTRIBUTION
    match read_yaml(path).get("distribution"):
        case "youtube_tiktok_series":
            return SERIES_DISTRIBUTION
        case "tiktok_full":
            return TIKTOK_FULL_DISTRIBUTION
        case "youtube_clips":
            return DEFAULT_DISTRIBUTION
        case _:
            raise ValueError(f"{path}: dạng dự án không hợp lệ")


def revision_distribution(revision: Path) -> Distribution:
    if revision.parent.name != "revisions":
        return DEFAULT_DISTRIBUTION
    return project_distribution(revision.parent.parent)


def create_project_v2(
    root: Path, slug: str, title: str, *, now: datetime, distribution: Distribution | None = None,
) -> Path:
    """Create a schema-2.0 project and publish its initial revision once."""
    # Keep the creation API stable; the selected topic card supplies the title.
    del now, title
    manifest = ProjectManifestV2(slug=slug, content_profile="explain_first_v1")
    project_dir = root / manifest.slug
    root.mkdir(parents=True, exist_ok=True)
    if project_dir.exists():
        raise FileExistsError(f"Project already exists: {project_dir}")
    if distribution is None and root.name == "projects":
        # Đường tạo từ hàng đợi hiện gọi API này bằng slug và title.
        distribution = next(
            (entry.distribution for entry in load_queue(root.parent) if entry.slug == slug),
            DEFAULT_DISTRIBUTION,
        )

    staging_dir = Path(mkdtemp(prefix=f".{manifest.slug}.tmp-", dir=root))
    revision_root = staging_dir / "revisions" / manifest.active_revision
    try:
        for directory in REVISION_DIRECTORIES:
            (revision_root / directory).mkdir(parents=True)

        write_yaml_atomic(staging_dir / "project.yaml", manifest.model_dump(mode="json"))
        if distribution is not None and distribution != DEFAULT_DISTRIBUTION:
            write_yaml_atomic(staging_dir / DISTRIBUTION_ARTIFACT, {"distribution": distribution})
            project_distribution(staging_dir)
        # Legacy roots remain readable; configured factories pin only accepted versions.
        from healthvideo.workflows.factory_standards import (
            STANDARDS_FILE,
            STYLE_SPEC_FILE,
            pin_standards,
        )
        if (
            root.name == 'projects'
            or (root.parent / STANDARDS_FILE).exists()
            or (root.parent / STYLE_SPEC_FILE).exists()
        ):
            # R5 is the current standard; a new project has no approvals to supersede,
            # so it pins R5 here instead of needing the PIN-gated adopt-r5 later.
            pin_standards(root.parent, staging_dir, quality_profile="r5_v1")
        _validate_staging(staging_dir, manifest)
        if project_dir.exists():
            raise FileExistsError(f"Project already exists: {project_dir}")
        staging_dir.rename(project_dir)
    except Exception:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise

    return project_dir


def _validate_staging(
    staging_dir: Path, manifest: ProjectManifestV2
) -> None:
    """Re-read the persisted manifest before publishing their directory."""
    loaded_manifest = ProjectManifestV2.model_validate(read_yaml(staging_dir / "project.yaml"))
    if loaded_manifest != manifest:
        raise ValueError("staged project manifest does not match the requested project")
    resolve_project_layout(staging_dir)


def _resolve_existing_project_dir(root: Path, slug: str) -> Path:
    if (
        not slug
        or len(slug) > 80
        or "/" in slug
        or "\\" in slug
        or ".." in slug
        or not _SLUG_RE.fullmatch(slug)
    ):
        raise ValueError(f"Slug không hợp lệ: {slug!r}")
    projects_base = (root / "projects").resolve()
    project_dir = (root / "projects" / slug).resolve()
    if not project_dir.is_relative_to(projects_base):
        raise ValueError("Thư mục dự án nằm ngoài phạm vi cho phép.")
    if not (project_dir / "project.yaml").is_file():
        raise FileNotFoundError(f"Không tìm thấy project: {slug}")
    return project_dir


def _append_distribution_history(project_dir: Path, entry: dict[str, Any]) -> None:
    history_path = project_dir / DISTRIBUTION_HISTORY_ARTIFACT
    entries: list[dict[str, Any]] = []
    if history_path.is_file():
        existing = read_yaml(history_path)
        if isinstance(existing, dict) and isinstance(existing.get("entries"), list):
            entries = list(existing["entries"])
    entries.append(entry)
    write_yaml_atomic(history_path, {"version": 1, "entries": entries})


def set_project_distribution(
    root: Path,
    slug: str,
    distribution: Distribution,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Đổi chế độ phân phối cho dự án đã có, bảo toàn cổng y khoa và ghi vết lịch sử.

    - Trước cổng y khoa (tới ``draft_ready``, kể cả side state resume về đó): đổi tự do giữa 3 chế độ.
    - Sau cổng y khoa (``medically_approved``, ``production_in_progress`` khi không có tiến trình dựng
      đang chạy, ``awaiting_video_review``, ``needs_production_revision``): chỉ cho phép
      ``youtube_clips`` -> ``tiktok_full`` (không đổi hash cổng y khoa). Nếu đang ở
      ``awaiting_video_review`` thì đưa về ``needs_production_revision`` qua ``reject_gate`` với lý do
      ``distribution_changed`` và đánh dấu vòng chấm sản phẩm cũ đã nộp.
    - Từ ``video_approved`` trở đi, hoặc đổi khỏi ``youtube_tiktok_series`` sau cổng y khoa: từ chối.
    """
    if distribution not in _VALID_DISTRIBUTIONS:
        raise ValueError(
            f"Dạng phân phối không hợp lệ: {distribution!r} "
            "(chỉ nhận youtube_clips, youtube_tiktok_series hoặc tiktok_full)."
        )
    project_dir = _resolve_existing_project_dir(root, slug)
    layout = resolve_project_layout(project_dir)
    project = layout.manifest
    assert isinstance(project, ProjectManifestV2)
    revision_root = layout.artifact_root
    current = project_distribution(project_dir)
    state = project.state
    timestamp = now if now is not None else datetime.now().astimezone()

    if state in _POST_VIDEO_LOCKED_STATES:
        raise ValueError(
            f"Không thể đổi dạng phân phối ở trạng thái {state.value}; "
            "phải mở lại cổng y khoa trước khi đổi."
        )

    is_pre_medical = (
        state in _PRE_MEDICAL_GATE_STATES
        or (
            state in RESUMABLE_SIDE_STATES
            and project.side_state is not None
            and project.side_state.resume_state in _PRE_MEDICAL_GATE_STATES
        )
    )

    state_after = state
    reason = "distribution_changed"

    if is_pre_medical:
        write_yaml_atomic(project_dir / DISTRIBUTION_ARTIFACT, {"distribution": distribution})
    elif state in _POST_MEDICAL_SWITCHABLE_STATES:
        from healthvideo.workflows.dashboard_operations import _production_marker_live

        if _production_marker_live(root, slug) is not None:
            raise ValueError(
                "Đang có tiến trình dựng video chạy cho dự án này; "
                "hãy chờ dựng xong hoặc dừng tiến trình trước khi đổi dạng phân phối."
            )
        if current == SERIES_DISTRIBUTION:
            raise ValueError(
                "Không thể đổi khỏi youtube_tiktok_series sau cổng y khoa vì dạng phân phối "
                "đã ràng buộc trong hồ sơ duyệt y khoa; phải mở lại cổng y khoa."
            )
        if not (current == DEFAULT_DISTRIBUTION and distribution == TIKTOK_FULL_DISTRIBUTION):
            raise ValueError(
                f"Sau cổng y khoa chỉ được đổi từ youtube_clips sang tiktok_full "
                f"(không đổi hash cổng y khoa); muốn đổi từ {current} sang {distribution} "
                "phải mở lại cổng y khoa."
            )
        if state is WorkflowState.AWAITING_VIDEO_REVIEW:
            from healthvideo.domain.gate_review import GateKind
            from healthvideo.workflows.gate_review import reject_gate

            # Dùng đúng đường chuyển trạng thái cổng video "yêu cầu sửa sản xuất"
            # nhưng không ghi vào hồ sơ góp ý chung và không tự cấp lượt chấm mới.
            reject_gate(
                project_dir,
                GateKind.VIDEO,
                reviewer="operator",
                reason="distribution_changed",
                resume_state=WorkflowState.PRODUCTION_IN_PROGRESS,
                now=timestamp,
                reason_code="distribution_changed",
                record_feedback=False,
            )
            state_after = WorkflowState.NEEDS_PRODUCTION_REVISION

        write_yaml_atomic(project_dir / DISTRIBUTION_ARTIFACT, {"distribution": distribution})

        from healthvideo.workflows import product_review

        if (revision_root / product_review.LOG).is_file() or (revision_root / product_review.PENDING).is_file():
            product_review.mark_submitted(revision_root)
    else:
        raise ValueError(
            f"Không thể đổi dạng phân phối ở trạng thái {state.value}; "
            "phải mở lại cổng y khoa hoặc đưa về trạng thái trước cổng y khoa."
        )

    entry = {
        "at": timestamp.isoformat(),
        "revision": project.active_revision,
        "from_distribution": current,
        "to_distribution": distribution,
        "state_before": state.value,
        "state_after": state_after.value,
        "reason": reason,
    }
    _append_distribution_history(project_dir, entry)
    return {
        "ok": True,
        "slug": slug,
        "revision": project.active_revision,
        "from_distribution": current,
        "distribution": distribution,
        "state_before": state.value,
        "state": state_after.value,
        "reason": reason,
    }
